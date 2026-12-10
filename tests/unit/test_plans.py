"""A validated plan is stored completely, in one transaction, or not at all."""

import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest

from talos.atlas.plan import Plan, PlannedGoal, PlannedTask, Role
from talos.errors import ConflictError, PlanError, StateError
from talos.memory.database import Database
from talos.memory.plans import PlanStore
from tests.builders import REGISTRY, label
from tests.memory_world import MemoryWorld, memory_world, new_id


@pytest.fixture
def world(tmp_path: Path) -> Iterator[MemoryWorld]:
    with memory_world(tmp_path / "state") as built:
        yield built


def diamond(goal_id: str | None = None) -> Plan:
    def task(key: str, *deps: str, inputs: tuple[str, ...] = ()) -> PlannedTask:
        return PlannedTask(
            key=key,
            role=Role.WRITER,
            label=label(),
            requirements=f"synthetic requirements {key}".encode(),
            criteria=b"synthetic criteria",
            depends_on=deps,
            inputs=inputs,
        )

    return Plan(
        goal=PlannedGoal(
            goal_id=goal_id or new_id(),
            owner_id="owner",
            domain="university",
            priority=3,
            label=label(),
        ),
        goal_text=b"synthetic goal",
        scope=frozenset({"university"}),
        tasks=(
            task("child", "left", "right", inputs=("right", "left")),
            task("left", "root", inputs=("root",)),
            task("right", "root"),
            task("root"),
        ),
    )


def count(world: MemoryWorld, table: str) -> int:
    return int(str(world.database.query(f"SELECT count(*) FROM {table}")[0][0]))  # noqa: S608


def test_plan_is_stored_completely(world: MemoryWorld) -> None:
    store = PlanStore(world.database, world.records)
    plan = diamond()
    ids = store.store(plan, REGISTRY)
    assert set(ids) == {"root", "left", "right", "child"}
    assert count(world, "tasks") == 4
    assert world.database.query("SELECT scope FROM goals") == [("university",)]
    inputs = world.database.query(
        "SELECT depends_on, position FROM task_inputs WHERE task_id = ? ORDER BY position",
        (ids["child"],),
    )
    assert inputs == [(ids["right"], 0), (ids["left"], 1)]
    deps = {
        str(r[0])
        for r in world.database.query(
            "SELECT depends_on FROM dependencies WHERE task_id = ?", (ids["child"],)
        )
    }
    assert deps == {ids["left"], ids["right"]}
    assert world.records.task_texts(ids["left"])[0] == b"synthetic requirements left"
    assert {str(r[0]) for r in world.database.query("SELECT DISTINCT state FROM tasks")} == {
        "pending"
    }


def test_invalid_plan_stores_nothing(world: MemoryWorld) -> None:
    plan = diamond()
    broken = plan.model_copy(update={"scope": frozenset({"astrology"})})
    with pytest.raises(PlanError):
        PlanStore(world.database, world.records).store(broken, REGISTRY)
    assert count(world, "goals") == 0
    assert count(world, "content") == 0
    assert world.content.digests() == ()


def test_failure_midway_stores_nothing(world: MemoryWorld, monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(self: Database, connection: sqlite3.Connection) -> None:
        raise sqlite3.OperationalError("disk full")

    monkeypatch.setattr(Database, "_commit", fail)
    with pytest.raises(StateError):
        PlanStore(world.database, world.records).store(diamond(), REGISTRY)
    monkeypatch.undo()
    for table in ("goals", "tasks", "dependencies", "task_inputs", "content"):
        assert count(world, table) == 0, table


def test_same_goal_twice_is_refused(world: MemoryWorld) -> None:
    store = PlanStore(world.database, world.records)
    goal_id = new_id()
    store.store(diamond(goal_id), REGISTRY)
    with pytest.raises(ConflictError):
        store.store(diamond(goal_id), REGISTRY)
    assert count(world, "tasks") == 4


@pytest.mark.parametrize("field", ["requirements", "criteria"])
def test_malformed_text_stores_nothing(world: MemoryWorld, field: str) -> None:
    plan = diamond()
    bad = plan.tasks[1].model_copy(update={field: b"" if field == "requirements" else b"\xff"})
    broken = plan.model_copy(update={"tasks": (plan.tasks[0], bad, *plan.tasks[2:])})
    with pytest.raises(PlanError):
        PlanStore(world.database, world.records).store(broken, REGISTRY)
    for table in ("goals", "tasks", "content"):
        assert count(world, table) == 0, table
    assert world.content.digests() == ()
