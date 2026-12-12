"""A validated plan is stored completely, in one transaction, or not at all."""

import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest

from talos.atlas.plan import Plan, PlannedGoal, PlannedTask, Role
from talos.council.checks import StructureChecks
from talos.council.levels import ReviewLevel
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
            criteria=(b"synthetic criteria",),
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
    bad = plan.tasks[1].model_copy(update={field: b"" if field == "requirements" else (b"\xff",)})
    broken = plan.model_copy(update={"tasks": (plan.tasks[0], bad, *plan.tasks[2:])})
    with pytest.raises(PlanError):
        PlanStore(world.database, world.records).store(broken, REGISTRY)
    for table in ("goals", "tasks", "content"):
        assert count(world, table) == 0, table
    assert world.content.digests() == ()


def reviewed_plan() -> Plan:
    return Plan(
        goal=PlannedGoal(
            goal_id=new_id(), owner_id="owner", domain="university", priority=1, label=label()
        ),
        goal_text=b"synthetic goal",
        scope=frozenset({"university"}),
        review_default=ReviewLevel.CHECKS,
        tasks=(
            PlannedTask(
                key="a",
                role=Role.WRITER,
                label=label(),
                requirements=b"synthetic requirements",
                criteria=(b"MARKER-criterion-one", b"MARKER-criterion-two", b"MARKER-three"),
                review_level=ReviewLevel.INDEPENDENT,
                checks=StructureChecks(headings=("# MARKER-heading",)),
            ),
            PlannedTask(
                key="b",
                role=Role.WRITER,
                label=label(),
                requirements=b"synthetic requirements b",
                criteria=(b"MARKER-b",),
                consequential=True,
            ),
        ),
    )


def test_stored_criteria_have_stable_ids_after_reopen(tmp_path: Path) -> None:
    import json

    from talos.council.checks import decode_checks

    state = tmp_path / "state"
    with memory_world(state) as world:
        ids = PlanStore(world.database, world.records).store(reviewed_plan(), REGISTRY)
    with memory_world(state) as reopened:
        _, criteria = reopened.records.task_texts(ids["a"])
        assert [c["id"] for c in json.loads(criteria)["criteria"]] == ["c1", "c2", "c3"]
        assert json.loads(criteria)["criteria"][1]["text"] == "MARKER-criterion-two"
        row = reopened.database.query(
            "SELECT review_level, consequential, criteria_count, checks_digest, acceptance,"
            " kind FROM tasks WHERE task_id = ?",
            (ids["a"],),
        )[0]
        assert row[:3] == ("independent", 0, 3)
        assert row[4:] == ("drafting", "work")
        spec = decode_checks(reopened.content.read(str(row[3])))
        assert spec.headings == ("# MARKER-heading",)
        assert reopened.database.query(
            "SELECT review_level, consequential, checks_digest FROM tasks WHERE task_id = ?",
            (ids["b"],),
        ) == [(None, 1, None)]
        assert reopened.database.query("SELECT review_default FROM goals") == [("checks",)]


def test_review_settings_are_stored_without_text_in_rows(world: MemoryWorld) -> None:
    PlanStore(world.database, world.records).store(reviewed_plan(), REGISTRY)
    tables = [
        str(r[0])
        for r in world.database.query("SELECT name FROM sqlite_master WHERE type = 'table'")
    ]
    for table in tables:
        for row in world.database.query(f"SELECT * FROM {table}"):  # noqa: S608
            assert "MARKER" not in repr(row), table
