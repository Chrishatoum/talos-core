"""The scheduler: ordering, parallelism, waiting reasons, wake-ups, pauses and fairness."""

import asyncio
from datetime import timedelta

import pytest

from talos.errors import ConflictError, StateError
from talos.forge.capacity import CapacityLimiter
from talos.forge.contract import (
    EventSink,
    ProviderFailure,
    ProviderReply,
    ProviderRequest,
    ProviderStatus,
)
from talos.memory.scheduling import SchedulingStore
from talos.models import Classification
from talos.nexus.scheduler import Wake
from tests.builders import CLOUD, LOCAL, standing
from tests.layout import Layout
from tests.memory_world import label
from tests.scheduler_world import SchedulerWorld, build_scheduler, instruction, replying
from tests.scheduling_world import finish_with_draft, planned, store_plan

INTERNAL = label(Classification.INTERNAL)


def run(world: SchedulerWorld) -> None:
    asyncio.run(world.scheduler.run_until_idle())


def order(world: SchedulerWorld) -> list[bytes]:
    calls = world.cloud.calls + world.local.calls
    return [c.instruction.content for c in calls]


def test_chain_runs_in_dependency_order(layout: Layout) -> None:
    world = build_scheduler(layout)
    ids = store_plan(
        world.memory, planned("a"), planned("b", "a", inputs=("a",)), planned("c", "b")
    )
    run(world)
    assert order(world) == [
        b"synthetic requirements a",
        b"synthetic requirements b",
        b"synthetic requirements c",
    ]
    assert {world.state(t) for t in ids.values()} == {"draft_ready"}


def test_parallel_branches_overlap(layout: Layout) -> None:
    active = {"now": 0, "most": 0}

    async def slow(request: ProviderRequest, emit: EventSink) -> object:
        active["now"] += 1
        active["most"] = max(active["most"], active["now"])
        await asyncio.sleep(0.05)
        active["now"] -= 1
        return ProviderReply("draft")

    world = build_scheduler(layout, cloud=slow, capacity=CapacityLimiter(per_destination=2))
    store_plan(world.memory, planned("left"), planned("right"))
    run(world)
    assert active["most"] == 2


def test_diamond_child_runs_once_with_both_drafts_in_order(layout: Layout) -> None:
    world = build_scheduler(layout, cloud=replying(lambda r: "from " + instruction(r).decode()[-1]))
    ids = store_plan(
        world.memory,
        planned("root"),
        planned("l", "root"),
        planned("r", "root"),
        planned("child", "l", "r", inputs=("r", "l")),
    )
    run(world)
    child_calls = [c for c in world.cloud.calls if c.instruction.content.endswith(b"child")]
    assert len(child_calls) == 1
    assert [i.content for i in child_calls[0].context[1:]] == [b"from r", b"from l"]
    assert world.state(ids["child"]) == "draft_ready"


def test_two_wakeups_launch_once(layout: Layout) -> None:
    world = build_scheduler(layout)
    ids = store_plan(world.memory, planned("a"))

    async def scenario() -> None:
        world.scheduler.wake(Wake.OWNER)
        world.scheduler.wake(Wake.GRANTS)
        world.scheduler._cycle(set(Wake))
        world.scheduler._cycle(set(Wake))  # the task is launched but has not begun
        await world.scheduler.run_until_idle()

    asyncio.run(scenario())
    assert len(world.executions()) == 1
    assert world.state(ids["a"]) == "draft_ready"


def test_busy_waits_on_the_chosen_destination_without_reroute(layout: Layout) -> None:
    world = build_scheduler(layout)
    slot = world.capacity.try_reserve(CLOUD.destination_id)
    assert slot is not None
    ids = store_plan(world.memory, planned("a"))
    run(world)
    assert world.waiting(ids["a"]) == ("capacity", CLOUD.destination_id)
    assert world.local.calls == [] and world.cloud.calls == []
    assert world.memory.database.query("SELECT count(*) FROM decisions") == [(0,)]
    ready = world.store.facts(ids["a"]).ready_since
    slot.close()  # wakes the scheduler

    async def resume() -> None:
        await world.scheduler.run_until_idle()

    asyncio.run(resume())
    assert world.executions()[0][1] == CLOUD.destination_id
    assert ready is not None


def test_release_wakes_and_starts_the_waiting_task(layout: Layout) -> None:
    world = build_scheduler(layout)
    slot = world.capacity.try_reserve(CLOUD.destination_id)
    assert slot is not None
    ids = store_plan(world.memory, planned("a"))

    async def scenario() -> None:
        await world.scheduler.run_until_idle()
        assert world.waiting(ids["a"]) == ("capacity", CLOUD.destination_id)
        slot.close()
        assert Wake.CAPACITY in world.scheduler._causes
        await world.scheduler.run_until_idle()

    asyncio.run(scenario())
    assert world.state(ids["a"]) == "draft_ready"


def test_grant_resolvable_denial_waits_and_grant_wake_dispatches(layout: Layout) -> None:
    world = build_scheduler(layout)
    ids = store_plan(world.memory, planned("a", task_label=INTERNAL))
    run(world)
    assert world.waiting(ids["a"]) == ("awaiting_approval", CLOUD.destination_id)
    assert world.cloud.calls == []
    run(world)  # an unrelated wake-up does not check it again
    assert world.memory.database.query("SELECT count(*) FROM decisions") == [(1,)]
    world.memory.grants.add(standing())
    world.scheduler.wake(Wake.GRANTS)
    run(world)
    assert world.state(ids["a"]) == "draft_ready"
    assert len(world.cloud.calls) == 1


def test_floor_denial_is_policy_blocked_and_grant_wake_ignores_it(layout: Layout) -> None:
    world = build_scheduler(layout)
    ids = store_plan(world.memory, planned("a"), planned("b", "a", inputs=("a",)))
    # A draft whose label names an unregistered category: the router does not judge
    # categories, Sentinel denies it, and no grant can fix that.
    finish_with_draft(
        world.memory, ids["a"], draft_label=label(Classification.PUBLIC, categories=("weather",))
    )
    run(world)
    assert world.waiting(ids["b"]) == ("policy_blocked", None)
    world.scheduler.wake(Wake.GRANTS)
    run(world)
    assert world.waiting(ids["b"]) == ("policy_blocked", None)
    assert world.cloud.calls == []


def test_revoked_while_waiting_for_capacity_waits_for_approval(layout: Layout) -> None:
    world = build_scheduler(layout)
    world.memory.grants.add(standing())
    slot = world.capacity.try_reserve(CLOUD.destination_id)
    assert slot is not None
    ids = store_plan(world.memory, planned("a", task_label=INTERNAL))
    run(world)
    assert world.waiting(ids["a"]) == ("capacity", CLOUD.destination_id)
    world.memory.grants.revoke("s1")
    slot.close()
    run(world)
    assert world.waiting(ids["a"]) == ("awaiting_approval", CLOUD.destination_id)
    assert world.cloud.calls == []


def failing(status: ProviderStatus, retry: int | None = None) -> object:
    async def behaviour(request: ProviderRequest, emit: EventSink) -> object:
        if request.instruction.content.endswith(b"a"):
            raise ProviderFailure(status, retry_after_seconds=retry)
        return ProviderReply("ok")

    return behaviour


def cloud_only(layout: Layout, behaviour: object) -> SchedulerWorld:
    from talos.nexus.router import RoutingTable
    from tests.scheduler_world import ALL_ROLES

    table = RoutingTable(capabilities={CLOUD.destination_id: ALL_ROLES}, preference=())
    return build_scheduler(layout, cloud=behaviour, table=table)  # type: ignore[arg-type]


def test_unavailable_cools_for_five_minutes_then_others_resume_without_retry(
    layout: Layout,
) -> None:
    world = cloud_only(layout, failing(ProviderStatus.UNAVAILABLE))
    ids = store_plan(world.memory, planned("a"))
    run(world)
    assert world.state(ids["a"]) == "failed"
    other = store_plan(world.memory, planned("b"))
    run(world)
    assert world.waiting(other["b"]) == ("destination_paused", CLOUD.destination_id)
    world.memory.clock.advance(minutes=5)
    world.scheduler.wake(Wake.TIMER)
    run(world)
    assert world.state(other["b"]) == "draft_ready"
    assert world.state(ids["a"]) == "failed"
    assert len([e for e in world.executions() if e[0] == ids["a"]]) == 1


def test_rate_limit_with_delay_cools_and_without_delay_pauses(layout: Layout) -> None:
    world = cloud_only(layout, failing(ProviderStatus.RATE_LIMITED, retry=90))
    store_plan(world.memory, planned("a"))
    run(world)
    cooled = world.store.destination_states()[CLOUD.destination_id]
    assert cooled.state == "cooling"
    assert cooled.until == world.memory.clock() + timedelta(seconds=90)
    world.store.clear_destination(CLOUD.destination_id)
    world.cloud._behaviour = failing(ProviderStatus.RATE_LIMITED)  # type: ignore[assignment]
    store_plan(world.memory, planned("a"))
    world.scheduler.wake(Wake.OWNER)
    run(world)
    paused = world.store.destination_states()[CLOUD.destination_id]
    assert (paused.state, paused.until) == ("paused", None)


def test_auth_error_pauses_until_cleared(layout: Layout) -> None:
    world = cloud_only(layout, failing(ProviderStatus.AUTH_ERROR))
    store_plan(world.memory, planned("a"))
    run(world)
    other = store_plan(world.memory, planned("b"))
    run(world)
    assert world.waiting(other["b"]) == ("destination_paused", CLOUD.destination_id)
    world.memory.clock.advance(days=1)
    world.scheduler.wake(Wake.TIMER)
    run(world)
    assert world.waiting(other["b"]) == ("destination_paused", CLOUD.destination_id)
    world.scheduler.clear_destination(CLOUD.destination_id)
    run(world)
    assert world.state(other["b"]) == "draft_ready"


def test_restricted_input_runs_only_on_local(layout: Layout) -> None:
    world = build_scheduler(layout)
    ids = store_plan(world.memory, planned("a"), planned("b", "a", inputs=("a",)))
    finish_with_draft(world.memory, ids["a"], draft_label=label(Classification.RESTRICTED))
    run(world)
    assert [e[1] for e in world.executions() if e[0] == ids["b"]] == [LOCAL.destination_id]
    assert world.cloud.calls == []


def test_older_low_priority_task_wins_a_slot_under_sustained_load(layout: Layout) -> None:
    started: list[bytes] = []
    holder: dict[str, SchedulerWorld] = {}

    async def busy(request: ProviderRequest, emit: EventSink) -> object:
        started.append(request.instruction.content)
        world = holder["world"]
        world.memory.clock.advance(minutes=10)
        if len(started) < 20:
            store_plan(world.memory, planned(f"high{len(started)}"), priority=9)
        return ProviderReply("ok")

    world = cloud_only(layout, busy)
    holder["world"] = world
    store_plan(world.memory, planned("low"), priority=0)
    store_plan(world.memory, planned("high0"), priority=9)
    run(world)
    position = started.index(b"synthetic requirements low")
    assert position <= 10, position  # aging reaches the cap after 9 rounds of 10 minutes


def test_ready_since_survives_capacity_waits_and_restart(layout: Layout) -> None:
    world = build_scheduler(layout)
    slot = world.capacity.try_reserve(CLOUD.destination_id)
    assert slot is not None
    ids = store_plan(world.memory, planned("a"))
    run(world)
    first = world.store.facts(ids["a"]).ready_since
    world.memory.clock.advance(minutes=30)
    run(world)
    assert world.store.facts(ids["a"]).ready_since == first
    from talos.memory.recovery import open_memory

    world.memory.database.close()
    reopened = open_memory(layout.state, world.memory.clock)
    try:
        store = SchedulingStore(reopened.database, reopened.content, world.memory.clock)
        assert store.facts(ids["a"]).ready_since == first
    finally:
        reopened.close()
    slot.close()


def test_clock_stepping_back_does_not_lower_priority(layout: Layout) -> None:
    from talos.nexus.scheduler import effective_priority

    world = build_scheduler(layout)
    ids = store_plan(world.memory, planned("a"), priority=4)
    world.store.mark_ready(ids["a"])
    facts = world.store.facts(ids["a"])
    now = world.memory.clock()
    assert effective_priority(facts, now - timedelta(hours=3)) == 4
    assert effective_priority(facts, now + timedelta(hours=30)) == 9


def test_database_error_stops_the_scheduler_and_is_raised(
    layout: Layout, monkeypatch: pytest.MonkeyPatch
) -> None:
    started = asyncio.Event()

    async def hang(request: ProviderRequest, emit: EventSink) -> object:
        started.set()
        await asyncio.Event().wait()
        return None

    world = build_scheduler(layout, cloud=hang)
    ids = store_plan(world.memory, planned("a"))

    def broken(self: SchedulingStore) -> object:
        raise StateError("the state database failed")

    async def scenario() -> None:
        runner = asyncio.create_task(world.scheduler.run_until_idle())
        await started.wait()
        monkeypatch.setattr(SchedulingStore, "pending", broken)
        world.scheduler.wake(Wake.OWNER)
        with pytest.raises(StateError):
            await runner

    asyncio.run(scenario())
    assert world.cloud.cancelled
    assert world.scheduler.in_flight() == frozenset()
    assert world.state(ids["a"]) == "interrupted"


def test_refused_begin_is_a_fault_not_a_skip(layout: Layout) -> None:
    world = build_scheduler(layout)
    ids = store_plan(world.memory, planned("a"))

    async def scenario() -> None:
        world.scheduler._cycle({Wake.STARTED})  # launched, not yet begun
        with world.memory.database.transaction():
            world.memory.database.execute(
                "UPDATE tasks SET state = 'cancelled', ended_at = ? WHERE task_id = ?",
                (world.memory.clock().isoformat(), ids["a"]),
            )
        with pytest.raises(ConflictError):
            await world.scheduler.run_until_idle()

    asyncio.run(scenario())
    assert world.cloud.calls == []


# Final review fixes: errors after a dispatch, cancel right after launch, done-callback race.


def test_errors_after_a_dispatch_stop_the_scheduler(
    layout: Layout, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = cloud_only(layout, failing(ProviderStatus.UNAVAILABLE))
    store_plan(world.memory, planned("a"))

    def broken(self: SchedulingStore, *args: object) -> None:
        raise StateError("the state database failed")

    monkeypatch.setattr(SchedulingStore, "cool", broken)
    with pytest.raises(StateError):
        run(world)


def test_errors_while_recording_a_denial_stop_the_scheduler(
    layout: Layout, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = build_scheduler(layout)
    store_plan(world.memory, planned("a", task_label=INTERNAL))
    real = SchedulingStore.record_route

    def broken(self: SchedulingStore, task_id: str, destination: str | None, reason: str) -> None:
        if reason == "awaiting_approval":
            raise StateError("the state database failed")
        real(self, task_id, destination, reason)

    monkeypatch.setattr(SchedulingStore, "record_route", broken)
    with pytest.raises(StateError):
        run(world)


def test_cancel_right_after_launch_does_not_fault(layout: Layout) -> None:
    world = build_scheduler(layout)
    ids = store_plan(world.memory, planned("a"))

    async def scenario() -> None:
        world.scheduler._cycle({Wake.STARTED})  # launched, not yet started
        world.scheduler.cancel_task(ids["a"])
        await world.scheduler.run_until_idle()

    asyncio.run(scenario())
    assert world.state(ids["a"]) == "cancelled"
    assert world.executions() == []
    assert world.scheduler.in_flight() == frozenset()


def test_wake_between_launch_and_first_step_keeps_tracking(
    layout: Layout, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def slow(request: ProviderRequest, emit: EventSink) -> object:
        await asyncio.sleep(0.05)
        return ProviderReply("ok")

    world = build_scheduler(layout, cloud=slow)
    store_plan(world.memory, planned("needs-grant", task_label=INTERNAL))
    real = SchedulingStore.record_route
    fired = {"done": False}

    def then_grant_wake(
        self: SchedulingStore, task_id: str, destination: str | None, reason: str
    ) -> None:
        real(self, task_id, destination, reason)
        if reason == "awaiting_approval" and not fired["done"]:
            fired["done"] = True  # a grant wake-up lands as the denied attempt winds down
            world.scheduler.wake(Wake.GRANTS)

    monkeypatch.setattr(SchedulingStore, "record_route", then_grant_wake)
    run(world)
    monkeypatch.undo()
    assert sum(world.scheduler._launching.values()) == 0
    assert world.scheduler.in_flight() == frozenset()
    store_plan(world.memory, planned("x"), planned("y"))
    world.scheduler.wake(Wake.OWNER)
    run(world)
    assert sum(world.scheduler._launching.values()) == 0
    busy = world.memory.database.query(
        "SELECT count(*) FROM route_decisions WHERE reason = 'capacity'"
    )
    assert int(str(busy[0][0])) <= 2  # no busy round trips


def test_failed_cancel_settling_stops_the_scheduler(
    layout: Layout, monkeypatch: pytest.MonkeyPatch
) -> None:
    started = asyncio.Event()

    async def hang(request: ProviderRequest, emit: EventSink) -> object:
        started.set()
        await asyncio.Event().wait()
        return None

    world = build_scheduler(layout, cloud=hang)
    ids = store_plan(world.memory, planned("a"))

    def broken(self: SchedulingStore, task_id: str) -> None:
        raise StateError("the state database failed")

    async def scenario() -> None:
        runner = asyncio.create_task(world.scheduler.run_until_idle())
        await started.wait()
        monkeypatch.setattr(SchedulingStore, "settle_cancelled", broken)
        world.scheduler.cancel_task(ids["a"])
        with pytest.raises(StateError):
            await runner

    asyncio.run(scenario())


# Owner review follow-up: cancelling the scheduler itself, and two outcomes at one destination.


@pytest.mark.parametrize("entry", ["run", "run_until_idle"])
def test_cancelling_the_scheduler_stops_its_workers(layout: Layout, entry: str) -> None:
    started = asyncio.Event()

    async def hang(request: ProviderRequest, emit: EventSink) -> object:
        started.set()
        await asyncio.Event().wait()
        return None

    world = build_scheduler(layout, cloud=hang)
    ids = store_plan(world.memory, planned("a"))

    async def scenario() -> None:
        runner = asyncio.create_task(getattr(world.scheduler, entry)())
        await started.wait()
        await asyncio.sleep(0)  # the loop is waiting for a wake-up
        runner.cancel()
        with pytest.raises(asyncio.CancelledError):
            await runner
        # Checked before asyncio.run's own shutdown would cancel any leftover worker.
        assert world.cloud.cancelled
        assert world.scheduler.in_flight() == frozenset()
        assert world.executions()[0][2] == "interrupted"
        assert world.state(ids["a"]) == "interrupted"

    asyncio.run(scenario())


@pytest.mark.parametrize("auth_first", [True, False])
def test_a_later_result_never_shortens_an_owner_pause(layout: Layout, auth_first: bool) -> None:
    gates = {"auth": asyncio.Event(), "down": asyncio.Event()}
    arrived = {"count": 0}

    async def two(request: ProviderRequest, emit: EventSink) -> object:
        name = "auth" if request.instruction.content.endswith(b"auth") else "down"
        arrived["count"] += 1
        await gates[name].wait()
        status = ProviderStatus.AUTH_ERROR if name == "auth" else ProviderStatus.UNAVAILABLE
        raise ProviderFailure(status)

    world = build_scheduler(layout, cloud=two, capacity=CapacityLimiter(per_destination=2))
    store_plan(world.memory, planned("auth"), planned("down"))

    async def scenario() -> None:
        runner = asyncio.create_task(world.scheduler.run_until_idle())
        while arrived["count"] < 2:
            await asyncio.sleep(0.01)
        first, second = ("auth", "down") if auth_first else ("down", "auth")
        gates[first].set()
        await asyncio.sleep(0.05)
        gates[second].set()
        await runner

    asyncio.run(scenario())
    state = world.store.destination_states()[CLOUD.destination_id]
    assert (state.state, state.until, state.reason) == ("paused", None, "auth_error")
