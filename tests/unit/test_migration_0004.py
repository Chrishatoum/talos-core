"""Migration 0004: the review schema, applied over populated Phase 4 state."""

import shutil
from pathlib import Path

import pytest

from talos.errors import ConflictError
from talos.forge.contract import ProviderStatus
from talos.forge.journal import AttemptOutcome
from talos.memory.content import ContentStore
from talos.memory.database import MIGRATIONS, Database
from talos.memory.journal import SqliteJournal
from talos.memory.records import Records, new_identifier
from talos.models import ContentItem
from talos.sentinel.policy import Decision, ReasonCode
from tests.memory_world import (
    CRITERIA,
    GOAL_TEXT,
    REQUIREMENTS,
    START,
    FakeClock,
    MemoryWorld,
    label,
    make_goal,
    make_task,
    memory_world,
)

WHEN = START.isoformat()


def allowed() -> Decision:
    return Decision(allowed=True, reason=ReasonCode.ALLOWED, destination_id="fake-cloud")


def first_three(tmp_path: Path) -> Path:
    directory = tmp_path / "phase4-migrations"
    directory.mkdir()
    for path in sorted(MIGRATIONS.glob("000[123]_*.sql")):
        shutil.copy(path, directory / path.name)
    return directory


def finish(journal: SqliteJournal, task_id: str, status: ProviderStatus) -> str:
    started = journal.begin(task_id, "fake-cloud", allowed)
    assert started.execution_id
    output = (
        ContentItem(label=label(), content=b"draft") if status is ProviderStatus.SUCCESS else None
    )
    journal.finish(started.execution_id, AttemptOutcome(status=status, output=output))
    return started.execution_id


def test_populated_phase_4_state_migrates(tmp_path: Path) -> None:
    state = tmp_path / "state"
    state.mkdir(mode=0o700)
    database = Database.open(state, migrations=first_three(tmp_path))
    assert database.version == 3
    clock = FakeClock()
    content = ContentStore(state / "memory" / "content")
    records = Records(database, content, clock)
    journal = SqliteJournal(database, content, clock)
    goal = make_goal()
    records.create_goal(goal, GOAL_TEXT)
    tasks = [make_task(goal.goal_id) for _ in range(3)]
    for task in tasks:
        records.create_task(task, REQUIREMENTS, CRITERIA)
    finish(journal, tasks[0].task_id, ProviderStatus.SUCCESS)
    finish(journal, tasks[1].task_id, ProviderStatus.PROVIDER_ERROR)
    write(
        database,
        "UPDATE tasks SET state = 'cancelled', ended_at = ? WHERE task_id = ?",
        (WHEN, tasks[2].task_id),
    )
    before = database.query("SELECT * FROM tasks ORDER BY task_id")
    database.close()

    migrated = Database.open(state)
    try:
        assert migrated.version == len(list(MIGRATIONS.glob("[0-9][0-9][0-9][0-9]_*.sql")))
        assert migrated.problems() == ()
        assert migrated.query("PRAGMA foreign_keys") == [(1,)]
        rows = migrated.query("SELECT * FROM tasks ORDER BY task_id")
        assert [r[:16] for r in rows] == before
        assert migrated.query(
            "SELECT DISTINCT kind, acceptance, revision_round, review_level, criteria_count"
            " FROM tasks"
        ) == [("work", "drafting", 0, None, None)]
        assert migrated.query("SELECT DISTINCT vendor FROM executions") == [(None,)]
        assert migrated.query("SELECT DISTINCT review_default FROM goals") == [(None,)]
    finally:
        migrated.close()


def write(database: Database, sql: str, parameters: tuple[object, ...] = ()) -> None:
    with database.transaction():
        database.execute(sql, parameters)


def rejected(world: MemoryWorld, sql: str, parameters: tuple[object, ...]) -> None:
    with pytest.raises(ConflictError):
        write(world.database, sql, parameters)


def verification(world: MemoryWorld, task_id: str, execution_id: str) -> str:
    verification_id = new_identifier()
    write(
        world.database,
        "INSERT INTO verifications (verification_id, task_id, execution_id, digest, level,"
        " round, checks, created_at) VALUES (?, ?, ?, ?, 'checks', 0, 'failed', ?)",
        (verification_id, task_id, execution_id, "a" * 64, WHEN),
    )
    return verification_id


def test_revision_round_and_kind_checks(tmp_path: Path) -> None:
    with memory_world(tmp_path / "state") as world:
        _, task = world.goal_with_task()
        tid = task.task_id
        rejected(world, "UPDATE tasks SET revision_round = 3 WHERE task_id = ?", (tid,))
        rejected(world, "UPDATE tasks SET kind = 'review' WHERE task_id = ?", (tid,))
        rejected(world, "UPDATE tasks SET acceptance = 'not_applicable' WHERE task_id = ?", (tid,))
        rejected(world, "UPDATE tasks SET acceptance = 'approved' WHERE task_id = ?", (tid,))
        rejected(world, "UPDATE tasks SET review_level = 'some' WHERE task_id = ?", (tid,))
        finish(world.journal, tid, ProviderStatus.SUCCESS)
        rejected(world, "UPDATE executions SET vendor = 'Not A Name'", ())


def test_one_verification_and_one_review_task_per_version(tmp_path: Path) -> None:
    with memory_world(tmp_path / "state") as world:
        _, task = world.goal_with_task()
        execution = finish(world.journal, task.task_id, ProviderStatus.SUCCESS)
        verification(world, task.task_id, execution)
        with pytest.raises(ConflictError):
            verification(world, task.task_id, execution)
        _, first = world.goal_with_task()
        _, second = world.goal_with_task()
        write(
            world.database,
            "UPDATE tasks SET kind = 'review', reviews_execution = ?,"
            " acceptance = 'not_applicable' WHERE task_id = ?",
            (execution, first.task_id),
        )
        rejected(
            world,
            "UPDATE tasks SET kind = 'review', reviews_execution = ?,"
            " acceptance = 'not_applicable' WHERE task_id = ?",
            (execution, second.task_id),
        )


def test_one_revision_per_verification(tmp_path: Path) -> None:
    with memory_world(tmp_path / "state") as world:
        _, task = world.goal_with_task()
        execution = finish(world.journal, task.task_id, ProviderStatus.SUCCESS)
        verification_id = verification(world, task.task_id, execution)
        insert = (
            "INSERT INTO revisions (verification_id, task_id, started_by, round, started_at)"
            " VALUES (?, ?, ?, ?, ?)"
        )
        write(world.database, insert, (verification_id, task.task_id, "automatic", 1, WHEN))
        rejected(world, insert, (verification_id, task.task_id, "owner", None, WHEN))
        other = verification(world, task.task_id, finish_again(world, task.task_id))
        rejected(world, insert, (other, task.task_id, "automatic", 3, WHEN))
        rejected(world, insert, (other, task.task_id, "automatic", 1, WHEN))  # round 1 again
        rejected(world, insert, (other, task.task_id, "owner", 2, WHEN))


def finish_again(world: MemoryWorld, task_id: str) -> str:
    write(
        world.database,
        "UPDATE tasks SET state = 'pending', ended_at = NULL, attempt_budget = 2 WHERE task_id = ?",
        (task_id,),
    )
    return finish(world.journal, task_id, ProviderStatus.SUCCESS)


def test_attempt_sources_name_exactly_one_kind_of_source(tmp_path: Path) -> None:
    with memory_world(tmp_path / "state") as world:
        _, task = world.goal_with_task()
        execution = finish(world.journal, task.task_id, ProviderStatus.SUCCESS)
        verification_id = verification(world, task.task_id, execution)
        insert = (
            "INSERT INTO attempt_sources (execution_id, position, kind, source_execution,"
            " source_verification) VALUES (?, ?, ?, ?, ?)"
        )
        rejected(world, insert, (execution, 0, "input", None, verification_id))
        rejected(world, insert, (execution, 0, "corrections", execution, None))
        rejected(world, insert, (execution, 0, "input", execution, verification_id))
        rejected(world, insert, (execution, 0, "guess", execution, None))
        write(world.database, insert, (execution, 0, "reviewed_draft", execution, None))
        write(world.database, insert, (execution, 1, "corrections", None, verification_id))
