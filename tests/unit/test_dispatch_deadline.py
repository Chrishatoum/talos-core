"""Deadlines, cancellation and revocation around the provider call."""

import asyncio
import contextlib
from datetime import datetime

import pytest

from talos.forge.contract import (
    EventSink,
    ProviderFailure,
    ProviderReply,
    ProviderRequest,
    ProviderStatus,
)
from talos.models import Classification
from talos.sentinel.authorizer import DisclosureDeniedError
from tests.builders import NOW, exact, item, standing
from tests.dispatch_world import DEADLINES, build, make_request, send
from tests.fakes.provider import FakeClock, hanging
from tests.layout import Layout


def test_deadline_passing_during_authorization_prevents_the_call(layout: Layout) -> None:
    clock = FakeClock()

    def slow_policy_clock() -> datetime:
        clock.advance(10)
        return NOW

    world = build(layout, clock=clock, policy_clock=slow_policy_clock)
    content = item(Classification.CONFIDENTIAL)
    world.store.add(exact(content.digest))
    result = send(world, context=(content,), timeout_seconds=10.0)  # exactly at the deadline
    assert result.status is ProviderStatus.TIMEOUT
    assert result.decision is not None
    assert result.decision.consumed_grant_ids == ("e1",)
    assert not world.provider.calls
    assert world.store.usable() == ()
    assert result.events == ()


def test_hanging_provider_is_cancelled(layout: Layout) -> None:
    world = build(layout, hanging())
    result = send(world, timeout_seconds=0.01)
    assert result.status is ProviderStatus.TIMEOUT
    assert world.provider.cancelled


@pytest.mark.parametrize(
    "outcome",
    [
        ProviderReply("late"),
        ProviderFailure(ProviderStatus.AUTH_ERROR),
        RuntimeError("late"),
        "malformed",
    ],
    ids=["reply", "failure", "error", "malformed"],
)
def test_late_outcome_is_a_timeout(layout: Layout, outcome: object) -> None:
    clock = FakeClock()

    async def late(request: ProviderRequest, emit: EventSink) -> object:
        clock.advance(121)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    result = send(build(layout, late, clock=clock))
    assert result.status is ProviderStatus.TIMEOUT
    assert result.output is None
    assert result.usage is None
    assert result.retry_after_seconds is None


def test_swallowed_deadline_cancellation_is_still_a_timeout(layout: Layout) -> None:
    async def stubborn(request: ProviderRequest, emit: EventSink) -> object:
        with contextlib.suppress(asyncio.CancelledError):
            await asyncio.Event().wait()
        return ProviderReply("late")

    result = send(build(layout, stubborn), timeout_seconds=0.01)
    assert result.status is ProviderStatus.TIMEOUT
    assert result.output is None


@pytest.mark.parametrize("swallow", [False, True])
def test_caller_cancellation_propagates(layout: Layout, swallow: bool) -> None:
    started = asyncio.Event()

    async def behaviour(request: ProviderRequest, emit: EventSink) -> object:
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            if not swallow:
                raise
        return ProviderReply("ignored")

    world = build(layout, behaviour)

    async def scenario() -> None:
        task = asyncio.create_task(world.dispatcher.dispatch(make_request()))
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(scenario())


@pytest.mark.parametrize("error", [ProviderFailure(ProviderStatus.AUTH_ERROR), RuntimeError()])
def test_caller_cancellation_survives_a_provider_that_raises_instead(
    layout: Layout, error: Exception
) -> None:
    started = asyncio.Event()

    async def behaviour(request: ProviderRequest, emit: EventSink) -> object:
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            raise error from None
        return None

    world = build(layout, behaviour)

    async def scenario() -> None:
        task = asyncio.create_task(world.dispatcher.dispatch(make_request()))
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(scenario())


def test_concurrent_calls_cannot_share_a_single_use_grant(layout: Layout) -> None:
    world = build(layout)
    content = item(Classification.CONFIDENTIAL)
    world.store.add(exact(content.digest))

    async def both() -> list[object]:
        request = make_request(context=(content,))
        calls = (world.dispatcher.dispatch(request) for _ in range(2))
        return list(await asyncio.gather(*calls, return_exceptions=True))

    outcomes = asyncio.run(both())
    assert sum(isinstance(o, DisclosureDeniedError) for o in outcomes) == 1
    assert len(world.provider.calls) == 1


def test_revocation_after_authorization_applies_to_the_next_call(layout: Layout) -> None:
    async def revoke_then_reply(request: ProviderRequest, emit: EventSink) -> object:
        world.store.revoke("s1")
        return ProviderReply("ok")

    world = build(layout, revoke_then_reply)
    world.store.add(standing())
    assert send(world, vault_paths=(DEADLINES,)).status is ProviderStatus.SUCCESS
    with pytest.raises(DisclosureDeniedError):
        send(world, vault_paths=(DEADLINES,))


def test_cancellation_error_invented_by_a_provider_is_a_provider_error(layout: Layout) -> None:
    """Only the caller may cancel the caller; a provider must not take the service down."""

    async def behaviour(request: ProviderRequest, emit: EventSink) -> object:
        raise asyncio.CancelledError

    result = send(build(layout, behaviour))
    assert result.status is ProviderStatus.PROVIDER_ERROR
    assert result.output is None
