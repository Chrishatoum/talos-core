"""Cancellation and destination cleanup are two facts, shown separately."""

import asyncio
from collections.abc import Callable

import pytest

from talos.errors import ConflictError
from talos.forge.capacity import CapacityLimiter
from talos.forge.contract import EventSink, ProviderReply, ProviderRequest, ProviderStatus
from talos.forge.journal import AttemptOutcome
from talos.forge.ledger import RunLedger
from talos.memory.recovery import open_memory
from talos.memory.scheduling import SchedulingStore
from talos.models import Classification, ContentItem
from talos.nexus.status import task_status
from talos.sentinel.policy import Decision, ReasonCode
from tests.builders import CLOUD
from tests.fakes.provider import Behaviour
from tests.layout import Layout
from tests.memory_world import label
from tests.scheduler_world import SchedulerWorld, build_scheduler
from tests.scheduling_world import goal_of, planned, store_plan


def hanging(started: asyncio.Event, on_cancel: Callable[[], None] | None = None) -> Behaviour:
    async def behaviour(request: ProviderRequest, emit: EventSink) -> object:
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            if on_cancel is not None:
                on_cancel()
            raise
        return None

    return behaviour


def status(world: SchedulerWorld, task_id: str) -> str:
    return task_status(
        world.store.facts(task_id), world.capacity.is_held, world.store.last_destination(task_id)
    )


def events(world: SchedulerWorld, task_id: str) -> list[str]:
    rows = world.memory.database.query(
        "SELECT kind FROM task_events WHERE task_id = ? ORDER BY sequence", (task_id,)
    )
    return [str(r[0]) for r in rows]


def test_cancel_pending_and_waiting_tasks_end_at_once(layout: Layout) -> None:
    world = build_scheduler(layout)
    slot = world.capacity.try_reserve(CLOUD.destination_id)
    assert slot is not None
    ids = store_plan(world.memory, planned("waiting"), planned("later", "waiting"))
    asyncio.run(world.scheduler.run_until_idle())
    assert status(world, ids["waiting"]) == "Pending: capacity (fake-cloud)"
    assert status(world, ids["later"]) == "Pending: dependencies"
    world.scheduler.cancel_task(ids["waiting"])
    assert status(world, ids["waiting"]) == "Cancelled"
    assert status(world, ids["later"]) == "Cancelled"
    slot.close()
    asyncio.run(world.scheduler.run_until_idle())
    assert world.cloud.calls == []


def test_cancel_running_shows_cancelling_then_cancelled(layout: Layout) -> None:
    started = asyncio.Event()
    world = build_scheduler(layout, cloud=hanging(started))
    ids = store_plan(world.memory, planned("a"))
    seen: list[str] = []

    async def scenario() -> None:
        runner = asyncio.create_task(world.scheduler.run_until_idle())
        await started.wait()
        assert status(world, ids["a"]) == "Running"
        world.scheduler.cancel_task(ids["a"])
        seen.append(status(world, ids["a"]))
        await runner

    asyncio.run(scenario())
    assert seen == ["Cancelling"]
    assert status(world, ids["a"]) == "Cancelled"
    assert world.memory.database.query("SELECT state FROM executions") == [("interrupted",)]


def test_held_destination_shows_cancelled_destination_held(layout: Layout) -> None:
    started = asyncio.Event()
    holder: dict[str, CapacityLimiter] = {}

    def hold() -> None:  # what the subprocess provider does when cleanup is unconfirmed
        holder["capacity"].hold(CLOUD.destination_id, "f" * 32)

    world = build_scheduler(layout, cloud=hanging(started, hold))
    holder["capacity"] = world.capacity
    ids = store_plan(world.memory, planned("a"))

    async def scenario() -> None:
        runner = asyncio.create_task(world.scheduler.run_until_idle())
        await started.wait()
        world.scheduler.cancel_task(ids["a"])
        await runner

    asyncio.run(scenario())
    assert status(world, ids["a"]) == "Cancelled · destination held"


def test_destination_held_after_restart_from_run_records(layout: Layout) -> None:
    world = build_scheduler(layout)
    ids = store_plan(world.memory, planned("a"))
    started = world.memory.journal.begin(
        ids["a"], CLOUD.destination_id, lambda: _allowed()
    ).execution_id
    assert started
    world.store.request_cancel(ids["a"])
    world.memory.database.close()
    ledger = RunLedger.open(layout.state)
    ledger.create(CLOUD.destination_id)  # a run whose cleanup was never confirmed
    limiter = CapacityLimiter(ledger)
    reopened = open_memory(layout.state, world.memory.clock)
    try:
        store = SchedulingStore(reopened.database, reopened.content, world.memory.clock)
        text = task_status(store.facts(ids["a"]), limiter.is_held, store.last_destination(ids["a"]))
        assert text == "Cancelled · destination held"
    finally:
        reopened.close()
        ledger.close()


def _allowed() -> Decision:
    return Decision(allowed=True, reason=ReasonCode.ALLOWED, destination_id=CLOUD.destination_id)


def test_completion_wins_race_keeps_draft_and_records_event(layout: Layout) -> None:
    holder: dict[str, SchedulerWorld] = {}

    async def finish_then_cancel(request: ProviderRequest, emit: EventSink) -> object:
        world = holder["world"]
        task_id = str(world.memory.database.query("SELECT task_id FROM tasks")[0][0])
        world.store.request_cancel(task_id)  # recorded while running; the reply still wins
        return ProviderReply("won the race")

    world = build_scheduler(layout, cloud=finish_then_cancel)
    holder["world"] = world
    ids = store_plan(world.memory, planned("a"))
    asyncio.run(world.scheduler.run_until_idle())
    assert world.state(ids["a"]) == "draft_ready"
    assert events(world, ids["a"]) == ["cancel_requested", "cancel_after_completion"]
    assert world.memory.database.query("SELECT count(*) FROM artifacts") == [(1,)]


def test_interruption_wins_race_refuses_late_outcome(layout: Layout) -> None:
    started = asyncio.Event()
    world = build_scheduler(layout, cloud=hanging(started))
    ids = store_plan(world.memory, planned("a"))

    async def scenario() -> None:
        runner = asyncio.create_task(world.scheduler.run_until_idle())
        await started.wait()
        world.scheduler.cancel_task(ids["a"])
        await runner

    asyncio.run(scenario())
    execution = str(world.memory.database.query("SELECT execution_id FROM executions")[0][0])
    late = AttemptOutcome(
        status=ProviderStatus.SUCCESS,
        output=ContentItem(label=label(Classification.PUBLIC), content=b"late"),
    )
    with pytest.raises(ConflictError):
        world.memory.journal.finish(execution, late)
    assert world.state(ids["a"]) == "cancelled"


def test_goal_cancel_with_waiting_and_running_tasks(layout: Layout) -> None:
    started = asyncio.Event()
    world = build_scheduler(
        layout,
        cloud=hanging(started),
        capacity=CapacityLimiter(per_destination=2),
    )
    ids = store_plan(
        world.memory,
        planned("waiting", task_label=label(Classification.INTERNAL)),
        planned("running"),
    )
    seen: dict[str, str] = {}

    async def scenario() -> None:
        runner = asyncio.create_task(world.scheduler.run_until_idle())
        await started.wait()
        await asyncio.sleep(0.05)  # the denied task has settled into waiting for approval
        seen["waiting before"] = status(world, ids["waiting"])
        world.scheduler.cancel_goal(goal_of(world.memory, ids["running"]))
        seen["waiting"] = status(world, ids["waiting"])
        seen["running"] = status(world, ids["running"])
        await runner

    asyncio.run(scenario())
    assert seen == {
        "waiting before": "Pending: awaiting_approval (fake-cloud)",
        "waiting": "Cancelled",
        "running": "Cancelling",
    }
    assert status(world, ids["running"]) == "Cancelled"


def test_propagation_leaves_drafts_and_attempts(layout: Layout) -> None:
    started = asyncio.Event()

    async def b_hangs(request: ProviderRequest, emit: EventSink) -> object:
        if request.instruction.content.endswith(b"b"):
            started.set()
            await asyncio.Event().wait()
        return ProviderReply("draft")

    world = build_scheduler(layout, cloud=b_hangs)
    ids = store_plan(world.memory, planned("a"), planned("b", "a"), planned("c", "b"))

    async def scenario() -> None:
        runner = asyncio.create_task(world.scheduler.run_until_idle())
        await started.wait()
        world.scheduler.cancel_task(ids["b"])
        await runner

    asyncio.run(scenario())
    assert [world.state(ids[k]) for k in "abc"] == ["draft_ready", "cancelled", "cancelled"]
    assert world.memory.database.query("SELECT count(*) FROM artifacts") == [(1,)]
    assert world.memory.database.query("SELECT count(*) FROM executions") == [(2,)]
    assert events(world, ids["c"]) == ["cancelled_by_dependency"]


def test_stop_cancels_in_flight_and_waits_for_cleanup(layout: Layout) -> None:
    started = asyncio.Event()
    world = build_scheduler(layout, cloud=hanging(started))
    ids = store_plan(world.memory, planned("a"))

    async def scenario() -> None:
        runner = asyncio.create_task(world.scheduler.run())
        await started.wait()
        await world.scheduler.stop()
        await runner

    asyncio.run(scenario())
    assert world.cloud.cancelled
    assert world.scheduler.in_flight() == frozenset()
    assert world.state(ids["a"]) == "interrupted"  # a stop is not a cancellation
