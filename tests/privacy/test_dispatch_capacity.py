"""Capacity is reserved before anything is read, authorized or spent."""

import asyncio

import pytest

from talos.errors import ContextAccessError, DispatchError
from talos.forge.capacity import CapacityLimiter
from talos.forge.contract import (
    EventSink,
    ProviderFailure,
    ProviderReply,
    ProviderRequest,
    ProviderStatus,
)
from talos.forge.dispatcher import Dispatcher
from talos.models import Classification
from talos.sentinel.authorizer import DisclosureDeniedError
from talos.vault.gateway import VaultReader
from tests.builders import CLOUD, exact, item
from tests.dispatch_world import DEADLINES, World, build, make_request, send, wire
from tests.fakes.provider import Behaviour, FakeProvider, hanging, raising, returning
from tests.layout import Layout

DESTINATION = CLOUD.destination_id


def free(limiter: CapacityLimiter) -> bool:
    slot = limiter.try_reserve(DESTINATION)
    if slot is None:
        return False
    slot.close()
    return True


def test_busy_reads_and_spends_nothing(layout: Layout, monkeypatch: pytest.MonkeyPatch) -> None:
    capacity = CapacityLimiter()
    assert capacity.try_reserve(DESTINATION) is not None
    world = build(layout, capacity=capacity)
    content = item(Classification.CONFIDENTIAL)
    world.store.add(exact(content.digest))
    reads: list[object] = []
    monkeypatch.setattr(VaultReader, "load", lambda self, paths: reads.append(paths))
    result = send(world, context=(content,), vault_paths=(DEADLINES,))
    assert result.status is ProviderStatus.BUSY
    assert reads == []
    assert [grant.grant_id for grant in world.store.usable()] == ["e1"]
    assert world.provider.calls == []
    assert result.decision is None
    assert result.output is None
    assert result.events == ()
    assert not result.destination_held
    assert (result.destination_id, result.vendor) == (DESTINATION, CLOUD.vendor)


def test_busy_does_not_wait(layout: Layout) -> None:
    world = build(layout, hanging())

    async def scenario() -> ProviderStatus:
        first = asyncio.create_task(world.dispatcher.dispatch(make_request()))
        while not world.provider.calls:
            await asyncio.sleep(0)
        second = await asyncio.wait_for(world.dispatcher.dispatch(make_request()), 1)
        assert not first.done()
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        return second.status

    assert asyncio.run(scenario()) is ProviderStatus.BUSY
    assert len(world.provider.calls) == 1


OUTCOMES: dict[str, Behaviour] = {
    "success": returning(ProviderReply("ok")),
    "failure": raising(ProviderFailure(ProviderStatus.AUTH_ERROR)),
    "error": raising(RuntimeError()),
    "timeout": hanging(),
}


@pytest.mark.parametrize("outcome", sorted(OUTCOMES))
def test_slot_is_free_after_a_call(layout: Layout, outcome: str) -> None:
    capacity = CapacityLimiter()
    world = build(layout, OUTCOMES[outcome], capacity=capacity)
    send(world, timeout_seconds=0.05)
    assert free(capacity)


@pytest.mark.parametrize(
    ("overrides", "error"),
    [
        ({"context": (item(Classification.CONFIDENTIAL),)}, DisclosureDeniedError),
        ({"timeout_seconds": 0.0}, DispatchError),
        ({"vault_paths": ("university/absent.md",)}, ContextAccessError),
    ],
    ids=["denial", "invalid request", "unreadable path"],
)
def test_slot_is_free_after_a_refusal(
    layout: Layout, overrides: dict[str, object], error: type[Exception]
) -> None:
    capacity = CapacityLimiter()
    world = build(layout, capacity=capacity)
    with pytest.raises(error):
        send(world, **overrides)
    assert free(capacity)


def test_slot_is_free_after_caller_cancellation(layout: Layout) -> None:
    capacity = CapacityLimiter()
    world = build(layout, hanging(), capacity=capacity)

    async def scenario() -> None:
        task = asyncio.create_task(world.dispatcher.dispatch(make_request()))
        while not world.provider.calls:
            await asyncio.sleep(0)
        assert not free(capacity)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(scenario())
    assert free(capacity)


def test_default_limiter_allows_one_call_per_destination(layout: Layout) -> None:
    world: World = build(layout)
    assert send(world).status is ProviderStatus.SUCCESS
    assert send(world).status is ProviderStatus.SUCCESS


@pytest.mark.parametrize("timeout", [False, True])
def test_held_destination_is_reported(layout: Layout, timeout: bool) -> None:
    capacity = CapacityLimiter()

    async def holds(request: ProviderRequest, emit: EventSink) -> object:
        capacity.hold(DESTINATION, "synthetic-run")
        if timeout:
            await asyncio.Event().wait()
        return ProviderReply("ok")

    world = build(layout, holds, capacity=capacity)
    first = send(world, timeout_seconds=0.05)
    assert first.destination_held
    second = send(world)
    assert second.status is ProviderStatus.BUSY
    assert second.destination_held
    assert len(world.provider.calls) == 1


class Owning(FakeProvider):
    def __init__(self, capacity: CapacityLimiter, destination_id: str = DESTINATION) -> None:
        super().__init__(returning(ProviderReply("ok")))
        self.capacity = capacity
        self.destination_id = destination_id


def test_provider_with_another_limiter_is_refused(layout: Layout) -> None:
    with pytest.raises(DispatchError):
        wire(layout, {DESTINATION: Owning(CapacityLimiter())}, capacity=CapacityLimiter())
    with pytest.raises(DispatchError):
        wire(layout, {DESTINATION: Owning(CapacityLimiter())})


def test_provider_sharing_the_limiter_is_accepted(layout: Layout) -> None:
    capacity = CapacityLimiter()
    dispatcher = wire(layout, {DESTINATION: Owning(capacity)}, capacity=capacity)
    assert isinstance(dispatcher, Dispatcher)


def test_provider_bound_to_another_destination_is_refused(layout: Layout) -> None:
    """Its holds would land elsewhere and leave the requested destination eligible."""
    capacity = CapacityLimiter()
    provider = Owning(capacity, "synthetic-other")
    with pytest.raises(DispatchError, match="destination"):
        wire(layout, {DESTINATION: provider}, capacity=capacity)


def test_provider_with_a_limiter_must_name_its_destination(layout: Layout) -> None:
    capacity = CapacityLimiter()
    provider = Owning(capacity)
    del provider.destination_id
    with pytest.raises(DispatchError, match="destination"):
        wire(layout, {DESTINATION: provider}, capacity=capacity)
