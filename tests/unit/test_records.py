"""Goals, tasks and dependencies."""

from collections.abc import Iterator
from pathlib import Path

import pytest

from talos.errors import ConflictError, StateError
from talos.memory.records import Task, TaskState, Unfinished
from talos.models import Classification
from tests.memory_world import (
    CRITERIA,
    GOAL_TEXT,
    REQUIREMENTS,
    MemoryWorld,
    build_world,
    label,
    make_goal,
    make_task,
    memory_world,
)


@pytest.fixture
def world(tmp_path: Path) -> Iterator[MemoryWorld]:
    with memory_world(tmp_path / "state") as built:
        yield built


def test_create_and_reload_after_reopen(tmp_path: Path) -> None:
    state = tmp_path / "state"
    first = build_world(state)
    goal, task = first.goal_with_task()
    first.database.close()
    second = build_world(state)
    try:
        assert second.records.get_goal(goal.goal_id) == goal
        assert second.records.get_task(task.task_id) == task
        assert second.records.goal_text(goal.goal_id) == GOAL_TEXT
        assert second.records.task_texts(task.task_id) == (REQUIREMENTS, CRITERIA)
        assert second.records.task_state(task.task_id) is TaskState.PENDING
    finally:
        second.database.close()


def test_repeated_create_changes_nothing(world: MemoryWorld) -> None:
    goal, task = world.goal_with_task()
    before = world.database.query("SELECT created_at FROM tasks")
    world.clock.advance(hours=1)
    world.records.create_goal(goal, GOAL_TEXT)
    world.records.create_task(task, REQUIREMENTS, CRITERIA)
    assert world.database.query("SELECT created_at FROM tasks") == before
    assert world.database.query("SELECT count(*) FROM goals") == [(1,)]


def test_conflicting_create_is_refused(world: MemoryWorld) -> None:
    goal, task = world.goal_with_task()
    with pytest.raises(ConflictError):
        world.records.create_goal(goal, b"different text")
    with pytest.raises(ConflictError):
        world.records.create_goal(goal.model_copy(update={"priority": 5}), GOAL_TEXT)
    with pytest.raises(ConflictError):
        world.records.create_task(task, b"different", CRITERIA)
    with pytest.raises(ConflictError):
        world.records.create_task(
            task.model_copy(update={"role": "reviewer"}), REQUIREMENTS, CRITERIA
        )


@pytest.mark.parametrize("target", ["goal", "task"])
def test_secret_is_never_written(world: MemoryWorld, target: str) -> None:
    secret = label(Classification.SECRET)
    goal = make_goal()
    if target == "goal":
        with pytest.raises(StateError):
            world.records.create_goal(goal.model_copy(update={"label": secret}), b"secret goal")
    else:
        world.records.create_goal(goal, GOAL_TEXT)
        with pytest.raises(StateError):
            world.records.create_task(
                make_task(goal.goal_id, label=secret), b"secret requirements", CRITERIA
            )
    stored = [world.content.read(d) for d in world.content.digests()]
    assert not any(b"secret" in data for data in stored)
    assert world.database.query("SELECT count(*) FROM tasks") == [(0,)]


def test_missing_classification_stays_null(world: MemoryWorld) -> None:
    goal = make_goal(label=label(None))
    world.records.create_goal(goal, GOAL_TEXT)
    assert world.database.query("SELECT classification FROM goals") == [(None,)]
    assert world.records.get_goal(goal.goal_id).label.classification is None


def test_unknown_or_foreign_dependency_is_refused(world: MemoryWorld) -> None:
    goal, task = world.goal_with_task()
    other = make_goal()
    world.records.create_goal(other, b"other goal")
    foreign = make_task(other.goal_id)
    world.records.create_task(foreign, REQUIREMENTS, CRITERIA)
    for missing in (
        make_task(goal.goal_id, depends_on=("f" * 32,)),
        make_task(goal.goal_id, depends_on=(foreign.task_id,)),
    ):
        with pytest.raises(ConflictError):
            world.records.create_task(missing, REQUIREMENTS, CRITERIA)
    assert world.database.query("SELECT count(*) FROM tasks") == [(2,)]
    dependent = make_task(goal.goal_id, depends_on=(task.task_id,))
    world.records.create_task(dependent, REQUIREMENTS, CRITERIA)
    assert world.records.get_task(dependent.task_id) == dependent


def test_only_pending_can_be_cancelled(world: MemoryWorld) -> None:
    _, task = world.goal_with_task()
    world.records.cancel_task(task.task_id)
    assert world.records.task_state(task.task_id) is TaskState.CANCELLED
    assert world.database.query("SELECT ended_at FROM tasks") != [(None,)]
    with pytest.raises(ConflictError):
        world.records.cancel_task(task.task_id)
    with pytest.raises(StateError):
        world.records.cancel_task("f" * 32)
    _, running = world.goal_with_task()
    with world.database.transaction():
        world.database.execute(
            "UPDATE tasks SET state='running' WHERE task_id=?", (running.task_id,)
        )
    with pytest.raises(ConflictError):
        world.records.cancel_task(running.task_id)


def test_unfinished_lists_ids_and_states(world: MemoryWorld) -> None:
    goal, pending = world.goal_with_task()
    _, cancelled = world.goal_with_task()
    world.records.cancel_task(cancelled.task_id)
    interrupted = make_task(goal.goal_id)
    world.records.create_task(interrupted, REQUIREMENTS, CRITERIA)
    with world.database.transaction():
        world.database.execute(
            "UPDATE tasks SET state='interrupted' WHERE task_id=?", (interrupted.task_id,)
        )
    listed = world.records.unfinished()
    assert {(u.task_id, u.state) for u in listed} == {
        (pending.task_id, TaskState.PENDING),
        (interrupted.task_id, TaskState.INTERRUPTED),
    }
    assert all(isinstance(u, Unfinished) for u in listed)
    assert isinstance(listed[0], Unfinished) and not isinstance(listed[0], Task)
