"""Scheduling state in the database: facts, waits, routes, pauses and owner decisions."""

from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import pytest

from talos.errors import ConflictError, StateError
from talos.forge.contract import ProviderStatus
from talos.memory.records import TaskState
from talos.memory.scheduling import SchedulingStore, WaitReason
from talos.models import Classification
from tests.memory_world import START, MemoryWorld, label, memory_world
from tests.scheduling_world import finish_with_draft, planned, start_attempt, store_plan


@pytest.fixture
def world(tmp_path: Path) -> Iterator[MemoryWorld]:
    with memory_world(tmp_path / "state") as built:
        yield built


@pytest.fixture
def store(world: MemoryWorld) -> SchedulingStore:
    return SchedulingStore(world.database, world.content, world.clock)


def chain(world: MemoryWorld) -> dict[str, str]:
    return store_plan(
        world, planned("a"), planned("b", "a", inputs=("a",)), planned("c", "b", inputs=("b",))
    )


def events(world: MemoryWorld, task_id: str) -> list[str]:
    rows = world.database.query(
        "SELECT kind FROM task_events WHERE task_id = ? ORDER BY sequence", (task_id,)
    )
    return [str(r[0]) for r in rows]


def state(world: MemoryWorld, task_id: str) -> TaskState:
    return world.records.task_state(task_id)


def test_pending_facts_include_dependency_states_and_inputs(
    world: MemoryWorld, store: SchedulingStore
) -> None:
    ids = chain(world)
    finish_with_draft(world, ids["a"], draft_label=label(Classification.RESTRICTED))
    facts = store.facts(ids["b"])
    assert facts.state is TaskState.PENDING
    assert facts.dependencies == ((ids["a"], TaskState.DRAFT_READY),)
    assert len(facts.inputs) == 1
    draft = facts.inputs[0]
    assert draft.task_id == ids["a"] and draft.digest is not None and draft.intact
    assert draft.label is not None and draft.label.classification is Classification.RESTRICTED
    assert facts.scope == frozenset({"university"})
    assert facts.own_content_intact
    assert {f.task_id for f in store.pending()} == {ids["b"], ids["c"]}
    assert store.facts(ids["c"]).inputs[0].digest is None  # b has no draft yet


def test_cancel_pending_ends_it_and_cascades(world: MemoryWorld, store: SchedulingStore) -> None:
    ids = chain(world)
    outcome = store.request_cancel(ids["a"])
    assert set(outcome.cancelled) == {ids["a"], ids["b"], ids["c"]}
    assert outcome.cancelling == ()
    assert all(state(world, t) is TaskState.CANCELLED for t in ids.values())
    assert events(world, ids["a"]) == ["cancel_requested"]
    assert events(world, ids["c"]) == ["cancelled_by_dependency"]


def test_cancel_running_only_requests(world: MemoryWorld, store: SchedulingStore) -> None:
    ids = chain(world)
    start_attempt(world, ids["a"])
    outcome = store.request_cancel(ids["a"])
    assert outcome.cancelling == (ids["a"],)
    assert state(world, ids["a"]) is TaskState.RUNNING
    assert store.facts(ids["a"]).cancel_requested
    assert state(world, ids["b"]) is TaskState.CANCELLED


def test_settle_cancelled_after_interruption(world: MemoryWorld, store: SchedulingStore) -> None:
    ids = chain(world)
    execution = start_attempt(world, ids["a"])
    store.request_cancel(ids["a"])
    world.journal.interrupt(execution)
    store.settle_cancelled(ids["a"])
    assert state(world, ids["a"]) is TaskState.CANCELLED
    assert world.database.query("SELECT state FROM executions") == [("interrupted",)]


def test_cancel_after_completion_keeps_draft(world: MemoryWorld, store: SchedulingStore) -> None:
    ids = chain(world)
    execution = start_attempt(world, ids["a"])
    store.request_cancel(ids["a"])
    from talos.forge.journal import AttemptOutcome
    from talos.models import ContentItem

    world.journal.finish(
        execution,
        AttemptOutcome(
            status=ProviderStatus.SUCCESS,
            output=ContentItem(label=label(Classification.PUBLIC), content=b"won"),
        ),
    )
    store.settle_cancelled(ids["a"])
    assert state(world, ids["a"]) is TaskState.DRAFT_READY
    assert events(world, ids["a"]) == ["cancel_requested", "cancel_after_completion"]
    assert world.database.query("SELECT count(*) FROM artifacts") == [(1,)]
    store.request_cancel(ids["a"])  # cancelling a finished task changes nothing more
    assert state(world, ids["a"]) is TaskState.DRAFT_READY


def test_cascade_never_touches_ended_tasks(world: MemoryWorld, store: SchedulingStore) -> None:
    ids = store_plan(world, planned("a"), planned("b", "a"), planned("c"))
    finish_with_draft(world, ids["a"])
    finish_with_draft(world, ids["c"])
    before = world.database.query("SELECT * FROM executions ORDER BY 1")
    store.cancel_goal(str(world.database.query("SELECT goal_id FROM tasks LIMIT 1")[0][0]))
    assert state(world, ids["a"]) is TaskState.DRAFT_READY
    assert state(world, ids["c"]) is TaskState.DRAFT_READY
    assert state(world, ids["b"]) is TaskState.CANCELLED
    assert world.database.query("SELECT * FROM executions ORDER BY 1") == before
    assert world.database.query("SELECT count(*) FROM artifacts") == [(2,)]


def test_retry_adds_one_attempt_and_resets_ready_since(
    world: MemoryWorld, store: SchedulingStore
) -> None:
    ids = store_plan(world, planned("a"))
    store.mark_ready(ids["a"])
    finish_with_draft(world, ids["a"], status=ProviderStatus.UNAVAILABLE)
    assert state(world, ids["a"]) is TaskState.FAILED
    store.retry(ids["a"])
    facts = store.facts(ids["a"])
    assert facts.state is TaskState.PENDING
    assert facts.ready_since is None
    assert world.database.query("SELECT attempt_budget, ended_at FROM tasks") == [(2, None)]
    assert events(world, ids["a"]) == ["retried"]
    start_attempt(world, ids["a"])  # the new attempt is allowed


def test_retry_refused_at_budget_10_and_for_other_states(
    world: MemoryWorld, store: SchedulingStore
) -> None:
    ids = store_plan(world, planned("a", budget=10), planned("b"))
    with pytest.raises(ConflictError):
        store.retry(ids["b"])  # pending
    with world.database.transaction():
        world.database.execute(
            "UPDATE tasks SET state = 'interrupted' WHERE task_id = ?", (ids["a"],)
        )
    with pytest.raises(ConflictError):
        store.retry(ids["a"])
    with pytest.raises(StateError):
        store.retry("f" * 32)


def test_abandon_cascades(world: MemoryWorld, store: SchedulingStore) -> None:
    ids = chain(world)
    execution = start_attempt(world, ids["a"])
    world.journal.interrupt(execution)
    outcome = store.abandon(ids["a"])
    assert state(world, ids["a"]) is TaskState.ABANDONED
    assert set(outcome.cancelled) == {ids["b"], ids["c"]}
    assert events(world, ids["a"]) == ["abandoned"]
    with pytest.raises(ConflictError):
        store.abandon(ids["a"])


def test_waiting_reason_and_destination(world: MemoryWorld, store: SchedulingStore) -> None:
    ids = store_plan(world, planned("a"))
    store.set_waiting(ids["a"], WaitReason.CAPACITY, "fake-cloud")
    facts = store.facts(ids["a"])
    assert (facts.wait_reason, facts.wait_destination) == (WaitReason.CAPACITY, "fake-cloud")
    store.set_waiting(ids["a"], None, None)
    assert store.facts(ids["a"]).wait_reason is None


def test_route_repeat_is_not_appended(world: MemoryWorld, store: SchedulingStore) -> None:
    ids = store_plan(world, planned("a"))
    store.record_route(ids["a"], "fake-cloud", "capacity")
    store.record_route(ids["a"], "fake-cloud", "capacity")
    store.record_route(ids["a"], "fake-cloud", "chosen")
    store.record_route(ids["a"], "fake-cloud", "capacity")
    rows = world.database.query("SELECT sequence, reason FROM route_decisions ORDER BY sequence")
    assert rows == [(0, "capacity"), (1, "chosen"), (2, "capacity")]


def test_mark_ready_keeps_first_time(world: MemoryWorld, store: SchedulingStore) -> None:
    ids = store_plan(world, planned("a"))
    store.mark_ready(ids["a"])
    world.clock.advance(minutes=30)
    store.mark_ready(ids["a"])
    store.set_waiting(ids["a"], WaitReason.CAPACITY, "fake-cloud")
    assert store.facts(ids["a"]).ready_since == START


def test_cooling_expires_and_paused_does_not(world: MemoryWorld, store: SchedulingStore) -> None:
    store.cool("fake-cloud", START + timedelta(minutes=5), "unavailable")
    store.pause("fake-local", "auth_error")
    world.clock.advance(minutes=5)
    store.expire_cooldowns()
    states = store.destination_states()
    assert set(states) == {"fake-local"}
    assert states["fake-local"].state == "paused" and states["fake-local"].until is None
    store.clear_destination("fake-local")
    assert store.destination_states() == {}


def test_input_content_refuses_altered_draft(world: MemoryWorld, store: SchedulingStore) -> None:
    ids = chain(world)
    finish_with_draft(world, ids["a"], draft=b"draft of a")
    assert [i.content for i in store.input_content(ids["b"])] == [b"draft of a"]
    digest = str(world.database.query("SELECT digest FROM artifacts")[0][0])
    (world.content._directory / digest).write_bytes(b"altered")
    assert not store.facts(ids["b"]).inputs[0].intact
    with pytest.raises(StateError):
        store.input_content(ids["b"])


def test_last_destination(world: MemoryWorld, store: SchedulingStore) -> None:
    ids = store_plan(world, planned("a"))
    assert store.last_destination(ids["a"]) is None
    start_attempt(world, ids["a"])
    assert store.last_destination(ids["a"]) == "fake-local"
