"""Migration 0002: the scheduling schema, applied over populated Phase 3 state."""

import shutil
from pathlib import Path

import pytest

from talos.errors import ConflictError, StateError
from talos.forge.contract import ProviderStatus
from talos.forge.journal import AttemptOutcome
from talos.memory.content import ContentStore
from talos.memory.database import MIGRATIONS, Database
from talos.memory.grants import SqliteGrantStore
from talos.memory.journal import SqliteJournal
from talos.memory.records import Records
from talos.memory.recovery import open_memory
from talos.memory.retention import purge
from talos.models import Classification, ContentItem
from talos.sentinel.policy import Decision, ReasonCode
from tests.builders import exact, item
from tests.memory_world import (
    CRITERIA,
    GOAL_TEXT,
    REQUIREMENTS,
    START,
    FakeClock,
    label,
    make_goal,
    make_task,
)

LATEST = len(list(MIGRATIONS.glob("[0-9][0-9][0-9][0-9]_*.sql")))
TABLES = (
    "content",
    "goals",
    "tasks",
    "dependencies",
    "grants",
    "decisions",
    "decision_digests",
    "decision_grants",
    "executions",
    "execution_events",
    "artifacts",
    "artifact_inputs",
    "observations",
)


def only_first(tmp_path: Path) -> Path:
    directory = tmp_path / "phase3-migrations"
    directory.mkdir()
    shutil.copy(MIGRATIONS / "0001_initial.sql", directory / "0001_initial.sql")
    return directory


def populated_phase_3(state: Path, tmp_path: Path) -> dict[str, list[tuple[object, ...]]]:
    state.mkdir(mode=0o700)
    database = Database.open(state, migrations=only_first(tmp_path))
    assert database.version == 1
    clock = FakeClock()
    content = ContentStore(state / "memory" / "content")
    records = Records(database, content, clock)
    journal = SqliteJournal(database, content, clock)
    grants = SqliteGrantStore(database, clock)
    goal = make_goal()
    records.create_goal(goal, GOAL_TEXT)
    first = make_task(goal.goal_id)
    second = make_task(goal.goal_id, depends_on=(first.task_id,))
    records.create_task(first, REQUIREMENTS, CRITERIA)
    records.create_task(second, REQUIREMENTS, CRITERIA)
    grants.add(exact(item(Classification.CONFIDENTIAL).digest))
    decision = Decision(
        allowed=True,
        reason=ReasonCode.ALLOWED,
        destination_id="fake-cloud",
        content_digests=("a" * 64,),
    )
    started = journal.begin(first.task_id, "fake-cloud", lambda: decision)
    assert started.execution_id
    journal.finish(
        started.execution_id,
        AttemptOutcome(
            status=ProviderStatus.SUCCESS, output=ContentItem(label=label(), content=b"draft")
        ),
    )
    snapshot = {t: database.query(f"SELECT * FROM {t} ORDER BY 1") for t in TABLES}  # noqa: S608
    database.close()
    return snapshot


def test_upgrade_keeps_phase_3_state(tmp_path: Path) -> None:
    state = tmp_path / "state"
    before = populated_phase_3(state, tmp_path)
    database = Database.open(state)
    try:
        assert database.version == LATEST
        assert database.query("PRAGMA foreign_keys") == [(1,)]
        assert database.problems() == ()
        for table in TABLES:
            rows = database.query(f"SELECT * FROM {table} ORDER BY 1")  # noqa: S608
            if table == "tasks":
                rows = [r[:12] for r in rows]  # the Phase 3 columns, in order
            if table == "goals":
                rows = [r[:9] for r in rows]
            if table == "executions":
                rows = [r[:10] for r in rows]  # Phase 5 adds the vendor
            assert rows == before[table], table
        assert database.query("SELECT DISTINCT scope FROM goals") == [("",)]
    finally:
        database.close()


def broken_third(tmp_path: Path, sql: str) -> Path:
    directory = tmp_path / "with-third"
    shutil.copytree(MIGRATIONS, directory)
    number = len(list(directory.glob("[0-9][0-9][0-9][0-9]_*.sql"))) + 1
    (directory / f"{number:04d}_broken.sql").write_text("-- talos: foreign-keys-off\n" + sql)
    return directory


def test_failed_fk_off_migration_changes_nothing_and_restores_enforcement(tmp_path: Path) -> None:
    state = tmp_path / "state"
    populated_phase_3(state, tmp_path)
    Database.open(state).close()
    broken = broken_third(tmp_path, "DROP TABLE dependencies;\nINSERT INTO nowhere VALUES (1);\n")
    with pytest.raises(StateError):
        Database.open(state, migrations=broken)
    database = Database.open(state)
    try:
        assert database.version == LATEST
        assert database.query("SELECT count(*) FROM dependencies") == [(1,)]
        assert database.query("PRAGMA foreign_keys") == [(1,)]
    finally:
        database.close()


def test_foreign_key_finding_refuses_commit(tmp_path: Path) -> None:
    state = tmp_path / "state"
    populated_phase_3(state, tmp_path)
    Database.open(state).close()
    dangling = broken_third(tmp_path, "DELETE FROM goals;\n")
    with pytest.raises(StateError, match="refer"):
        Database.open(state, migrations=dangling)
    database = Database.open(state)
    try:
        assert database.version == LATEST
        assert database.query("SELECT count(*) FROM goals") == [(1,)]
        assert database.query("PRAGMA foreign_keys") == [(1,)]
    finally:
        database.close()


def test_abandoned_and_wait_columns_are_checked(tmp_path: Path) -> None:
    from tests.memory_world import memory_world

    with memory_world(tmp_path / "state") as world:
        _, task = world.goal_with_task()
        tid = task.task_id
        when = START.isoformat()
        bad = [
            ("UPDATE tasks SET state = 'abandoned' WHERE task_id = ?", (tid,)),  # no ended_at
            ("UPDATE tasks SET wait_reason = 'whatever' WHERE task_id = ?", (tid,)),
            (
                "UPDATE tasks SET wait_reason = 'capacity' WHERE task_id = ?",
                (tid,),
            ),  # no destination
            (
                "UPDATE tasks SET wait_reason = 'dependencies', wait_destination = 'fake-cloud'"
                " WHERE task_id = ?",
                (tid,),
            ),
            (
                "UPDATE tasks SET state = 'cancelled', ended_at = ?, wait_reason = 'dependencies'"
                " WHERE task_id = ?",
                (when, tid),
            ),
            ("UPDATE tasks SET ready_since = 'x' WHERE task_id = ?", (tid,)),
            (
                "INSERT INTO route_decisions (task_id, sequence, decided_at, destination_id,"
                " reason) VALUES (?, 0, ?, NULL, 'maybe')",
                (tid, when),
            ),
            (
                "INSERT INTO destination_states (destination_id, state, until, reason, changed_at)"
                " VALUES ('fake-cloud', 'cooling', NULL, 'unavailable', ?)",
                (when,),
            ),
            (
                "INSERT INTO destination_states (destination_id, state, until, reason, changed_at)"
                " VALUES ('fake-cloud', 'paused', ?, 'auth_error', ?)",
                (when, when),
            ),
            (
                "INSERT INTO task_events (task_id, sequence, at, kind) VALUES (?, 0, ?, 'noted')",
                (tid, when),
            ),
            ("UPDATE goals SET scope = 'Not A Name'", ()),
        ]
        for sql, parameters in bad:
            with pytest.raises(ConflictError), world.database.transaction():
                world.database.execute(sql, parameters)
        with world.database.transaction():
            world.database.execute(
                "UPDATE tasks SET state = 'abandoned', ended_at = ? WHERE task_id = ?", (when, tid)
            )
            world.database.execute(
                "INSERT INTO task_events (task_id, sequence, at, kind)"
                " VALUES (?, 0, ?, 'abandoned')",
                (tid, when),
            )


def test_reconcile_settles_cancel_requested_as_cancelled(tmp_path: Path) -> None:
    from tests.memory_world import memory_world

    state = tmp_path / "state"
    with memory_world(state) as world:
        ids = []
        for _ in range(2):
            _, task = world.goal_with_task()
            decision = Decision(
                allowed=True, reason=ReasonCode.ALLOWED, destination_id="fake-cloud"
            )
            assert world.journal.begin(task.task_id, "fake-cloud", lambda: decision).execution_id  # noqa: B023
            ids.append(task.task_id)
        with world.database.transaction():
            world.database.execute(
                "UPDATE tasks SET cancel_requested_at = ? WHERE task_id = ?",
                (START.isoformat(), ids[0]),
            )
    memory = open_memory(state)
    try:
        states = {
            str(t): str(v) for t, v in memory.database.query("SELECT task_id, state FROM tasks")
        }
        assert states == {ids[0]: "cancelled", ids[1]: "interrupted"}
        assert memory.database.query(
            "SELECT ended_at IS NOT NULL FROM tasks WHERE task_id = ?", (ids[0],)
        ) == [(1,)]
        assert memory.database.query("SELECT DISTINCT state FROM executions") == [("interrupted",)]
    finally:
        memory.close()


def test_failed_task_keeps_its_goal_from_purge(tmp_path: Path) -> None:
    from datetime import timedelta

    from tests.memory_world import memory_world

    with memory_world(tmp_path / "state") as world:
        _, task = world.goal_with_task()
        decision = Decision(allowed=True, reason=ReasonCode.ALLOWED, destination_id="fake-cloud")
        started = world.journal.begin(task.task_id, "fake-cloud", lambda: decision)
        assert started.execution_id
        world.journal.finish(started.execution_id, AttemptOutcome(status=ProviderStatus.TIMEOUT))
        report = purge(world.database, world.content, START + timedelta(days=400))
        assert report.goals_removed == 0
        assert world.database.query("SELECT state FROM tasks") == [("failed",)]
        assert len(world.content.digests()) == 3
