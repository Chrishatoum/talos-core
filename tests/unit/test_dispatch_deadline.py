"""Deadlines, cancellation and revocation around the provider call."""

import asyncio
import contextlib
from collections.abc import Callable
from datetime import datetime
from typing import Any

import pytest

from talos.forge import dispatcher
from talos.forge.contract import (
    EventKind,
    EventSink,
    ProviderEvent,
    ProviderFailure,
    ProviderReply,
    ProviderRequest,
    ProviderStatus,
)
from talos.forge.events import EventRecorder
from talos.models import Classification
from talos.sentinel.authorizer import DisclosureDeniedError
from tests.builders import NOW, exact, item, standing
from tests.dispatch_world import DEADLINES, build, make_request, send
from tests.fakes.provider import FakeClock, hanging
from tests.layout import Layout


def test_time_spent_authorizing_and_committing_does_not_count_against_the_deadline(
    layout: Layout,
) -> None:
    """The deadline is read after the attempt is committed (Phase 3 design), so a slow
    commit cannot leave a spent grant with no call."""
    clock = FakeClock()

    def slow_policy_clock() -> datetime:
        clock.advance(10)
        return NOW

    world = build(layout, clock=clock, policy_clock=slow_policy_clock)
    content = item(Classification.CONFIDENTIAL)
    world.store.add(exact(content.digest))
    result = send(world, context=(content,), timeout_seconds=10.0)
    assert result.status is ProviderStatus.SUCCESS
    assert result.decision is not None
    assert result.decision.consumed_grant_ids == ("e1",)
    assert len(world.provider.calls) == 1
    assert world.store.usable() == ()


def _spend_time_during(
    monkeypatch: pytest.MonkeyPatch, step: str, clock: FakeClock, seconds: float
) -> None:
    """Make one preparation step between authorization and the call take ``seconds``."""
    original: Callable[..., Any] = getattr(dispatcher, step)

    def slow(*args: Any, **kwargs: Any) -> Any:
        clock.advance(seconds)
        return original(*args, **kwargs)

    monkeypatch.setattr(dispatcher, step, slow)


PREPARATION = ["derive_label", "ProviderRequest", "EventRecorder"]


@pytest.mark.parametrize("step", PREPARATION)
def test_deadline_passing_during_preparation_prevents_the_call(
    layout: Layout, monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    clock = FakeClock()
    world = build(layout, clock=clock)
    content = item(Classification.CONFIDENTIAL)
    world.store.add(exact(content.digest))
    _spend_time_during(monkeypatch, step, clock, 10)  # exactly at the deadline
    result = send(world, context=(content,), timeout_seconds=10.0)
    assert not world.provider.calls
    assert result.status is ProviderStatus.TIMEOUT
    assert result.decision is not None
    assert result.decision.consumed_grant_ids == ("e1",)
    assert world.store.usable() == ()
    assert result.output is None
    assert result.events == ()


@pytest.mark.parametrize("step", PREPARATION)
def test_timer_covers_only_the_time_left_after_preparation(
    layout: Layout, monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    clock = FakeClock()
    world = build(layout, hanging(), clock=clock)
    _spend_time_during(monkeypatch, step, clock, 599.99)

    async def scenario() -> ProviderStatus:
        request = make_request(timeout_seconds=600.0)
        # The guard fails the test if the timer was armed with the earlier time reading.
        result = await asyncio.wait_for(world.dispatcher.dispatch(request), 5)
        return result.status

    assert asyncio.run(scenario()) is ProviderStatus.TIMEOUT
    assert world.provider.cancelled


@pytest.mark.parametrize("swallow", [False, True])
def test_events_after_caller_cancellation_are_ignored(layout: Layout, swallow: bool) -> None:
    started = asyncio.Event()
    sinks: list[EventSink] = []

    async def behaviour(request: ProviderRequest, emit: EventSink) -> object:
        sinks.append(emit)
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
    recorder = getattr(sinks[0], "__self__", None)
    assert isinstance(recorder, EventRecorder)
    sinks[0](ProviderEvent(EventKind.OUTPUT, output_bytes=1))
    sinks[0](ProviderEvent(EventKind.STARTED))  # invalid, so an open recorder counts it
    assert recorder.dropped == 0
    assert [event.kind for event in recorder.finish()] == [EventKind.STARTED, EventKind.FINISHED]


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
        calls = (world.dispatcher.dispatch(make_request(context=(content,))) for _ in range(2))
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
