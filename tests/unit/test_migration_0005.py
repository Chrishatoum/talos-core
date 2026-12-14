"""Migration 0005: owner versions, review and disclosure requests, and the draft workspace."""

import shutil
from pathlib import Path

import pytest

from talos.config import load_installation
from talos.errors import ConfigError, ConflictError
from talos.forge.contract import ProviderStatus
from talos.memory.content import ContentStore
from talos.memory.database import MIGRATIONS, Database
from talos.memory.journal import SqliteJournal
from talos.memory.records import Records, new_identifier
from talos.models import Destination, DestinationKind
from talos.sentinel.registry import PolicyRegistry
from tests.layout import Layout
from tests.memory_world import (
    CRITERIA,
    GOAL_TEXT,
    REQUIREMENTS,
    START,
    FakeClock,
    MemoryWorld,
    make_goal,
    make_task,
    memory_world,
)
from tests.unit.test_migration_0004 import finish, write

WHEN = START.isoformat()
LATER = START.replace(year=START.year + 1).isoformat()


def first_four(tmp_path: Path) -> Path:
    directory = tmp_path / "phase5-migrations"
    directory.mkdir()
    for path in sorted(MIGRATIONS.glob("000[1234]_*.sql")):
        shutil.copy(path, directory / path.name)
    return directory


def test_migration_0005_keeps_every_execution_and_reference(tmp_path: Path) -> None:
    state = tmp_path / "state"
    state.mkdir(mode=0o700)
    database = Database.open(state, migrations=first_four(tmp_path))
    assert database.version == 4
    clock = FakeClock()
    content = ContentStore(state / "memory" / "content")
    records = Records(database, content, clock)
    journal = SqliteJournal(database, content, clock)
    goal = make_goal()
    records.create_goal(goal, GOAL_TEXT)
    tasks = [make_task(goal.goal_id) for _ in range(2)]
    for task in tasks:
        records.create_task(task, REQUIREMENTS, CRITERIA)
    first = finish(journal, tasks[0].task_id, ProviderStatus.SUCCESS)
    finish(journal, tasks[1].task_id, ProviderStatus.PROVIDER_ERROR)
    write(
        database,
        "INSERT INTO verifications (verification_id, task_id, execution_id, digest, level,"
        " round, checks, created_at) VALUES (?, ?, ?, ?, 'checks', 0, 'failed', ?)",
        (new_identifier(), tasks[0].task_id, first, "a" * 64, WHEN),
    )
    executions = database.query("SELECT * FROM executions ORDER BY execution_id")
    artifacts = database.query("SELECT * FROM artifacts ORDER BY execution_id")
    verifications = database.query("SELECT * FROM verifications")
    database.close()

    migrated = Database.open(state)
    try:
        assert migrated.version == len(list(MIGRATIONS.glob("[0-9][0-9][0-9][0-9]_*.sql")))
        assert migrated.problems() == ()
        rows = migrated.query("SELECT * FROM executions ORDER BY execution_id")
        assert [r[:-1] for r in rows] == executions
        assert {r[-1] for r in rows} == {"provider"}
        assert migrated.query("SELECT * FROM artifacts ORDER BY execution_id") == artifacts
        assert migrated.query("SELECT * FROM verifications") == verifications
        assert migrated.query(
            "SELECT name FROM sqlite_master WHERE name = 'one_open_execution_per_task'"
        ) == [("one_open_execution_per_task",)]
    finally:
        migrated.close()


def owner_row(world: MemoryWorld, task_id: str, **values: object) -> None:
    row = {
        "execution_id": new_identifier(),
        "task_id": task_id,
        "attempt": 9,
        "destination_id": "owner",
        "decision_id": None,
        "state": "finished",
        "status": "success",
        "dropped_events": 0,
        "started_at": WHEN,
        "ended_at": WHEN,
        "vendor": "owner",
        "origin": "owner",
        **values,
    }
    write(
        world.database,
        f"INSERT INTO executions ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})",  # noqa: S608
        tuple(row.values()),
    )


def test_owner_execution_checks(tmp_path: Path) -> None:
    with memory_world(tmp_path / "state") as world:
        _, task = world.goal_with_task()
        owner_row(world, task.task_id)
        for bad in (
            {"attempt": 10, "vendor": "b"},
            {"attempt": 11, "destination_id": "fake-cloud"},
            {"attempt": 12, "status": "timeout"},
            {"attempt": 13, "origin": "provider"},
        ):
            with pytest.raises(ConflictError):
                owner_row(world, task.task_id, **bad)


def request(world: MemoryWorld, task_id: str, execution_id: str, **values: object) -> None:
    row = {
        "request_id": new_identifier(),
        "task_id": task_id,
        "execution_id": execution_id,
        "digest": "b" * 64,
        "presented_at": WHEN,
        "expires_at": LATER,
        "state": "open",
        "decided_at": None,
        "decided_by": None,
        "override_reason": None,
        **values,
    }
    write(
        world.database,
        f"INSERT INTO review_requests ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})",  # noqa: S608
        tuple(row.values()),
    )


def provider_draft(world: MemoryWorld, task_id: str) -> str:
    journal = SqliteJournal(world.database, world.content, world.clock)
    return finish(journal, task_id, ProviderStatus.SUCCESS)


def test_one_open_review_request_per_task(tmp_path: Path) -> None:
    with memory_world(tmp_path / "state") as world:
        _, task = world.goal_with_task()
        execution = provider_draft(world, task.task_id)
        request(world, task.task_id, execution)
        with pytest.raises(ConflictError):
            request(world, task.task_id, execution)
        request(world, task.task_id, execution, state="expired", decided_at=WHEN)


def test_decided_request_needs_decided_by(tmp_path: Path) -> None:
    with memory_world(tmp_path / "state") as world:
        _, task = world.goal_with_task()
        execution = provider_draft(world, task.task_id)
        with pytest.raises(ConflictError):
            request(world, task.task_id, execution, state="approved", decided_at=WHEN)
        with pytest.raises(ConflictError):
            request(
                world,
                task.task_id,
                execution,
                state="rejected",
                decided_at=WHEN,
                decided_by="owner",
                override_reason="review_failed",
            )
        request(
            world,
            task.task_id,
            execution,
            state="approved",
            decided_at=WHEN,
            decided_by="owner",
            override_reason="review_failed",
        )


def test_config_owner_id_is_optional_and_validated(layout: Layout) -> None:
    plain = load_installation(layout.write_config(), package_dir=layout.package)
    assert plain.config.owner_id is None
    text = layout.config_text().replace(
        "schema_version = 1\n", 'schema_version = 1\nowner_id = "owner"\n'
    )
    named = load_installation(layout.write_config(text), package_dir=layout.package)
    assert named.config.owner_id == "owner"
    with pytest.raises(ConfigError):
        load_installation(
            layout.write_config(text.replace('"owner"', '"Owner *"')), package_dir=layout.package
        )


@pytest.mark.parametrize(
    "destination",
    [
        Destination(destination_id="owner", kind=DestinationKind.LOCAL_PROCESSOR, vendor="a"),
        Destination(destination_id="fake-x", kind=DestinationKind.LOCAL_PROCESSOR, vendor="owner"),
    ],
)
def test_registry_refuses_reserved_owner_destination(destination: Destination) -> None:
    with pytest.raises(ValueError, match="reserved"):
        PolicyRegistry(domains=frozenset(), categories=frozenset(), destinations=(destination,))
