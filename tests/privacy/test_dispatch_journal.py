"""Every dispatch is recorded: committed before the call, saved after it, never repeated."""

import asyncio
import sqlite3
from typing import Any

import pytest

from talos.errors import DispatchError, StateError
from talos.forge.capacity import CapacityLimiter
from talos.forge.contract import EventSink, ProviderReply, ProviderRequest, ProviderStatus
from talos.forge.dispatcher import Dispatcher
from talos.forge.journal import AttemptOutcome
from talos.memory.database import Database
from talos.memory.journal import SqliteJournal
from talos.memory.records import TaskState
from talos.models import Classification
from talos.sentinel.authorizer import DisclosureAuthorizer, DisclosureDeniedError
from talos.sentinel.grants import GrantStore
from talos.vault.gateway import VaultReader
from tests.builders import CLOUD, LOCAL, NOW, REGISTRY, exact, item
from tests.dispatch_world import build, make_request, memory_for, new_task, send
from tests.fakes.provider import FakeClock, hanging
from tests.layout import Layout
from tests.memory_world import MemoryWorld


def rows(world: MemoryWorld, sql: str) -> list[tuple[object, ...]]:
    return world.database.query(sql)


def secret_grant(world: Any) -> Any:
    content = item(Classification.CONFIDENTIAL)
    world.store.add(exact(content.digest))
    return content


def test_record_is_committed_before_the_call(layout: Layout) -> None:
    seen: list[tuple[list[Any], list[Any], list[Any]]] = []
    path = layout.state / "memory" / "talos.db"

    async def behaviour(request: ProviderRequest, emit: EventSink) -> object:
        other = sqlite3.connect(path)
        try:
            seen.append(
                (
                    other.execute("SELECT state FROM executions").fetchall(),
                    other.execute("SELECT state FROM grants").fetchall(),
                    other.execute("SELECT allowed FROM decisions").fetchall(),
                )
            )
        finally:
            other.close()
        return ProviderReply("ok")

    world = build(layout, behaviour)
    content = secret_grant(world)
    result = send(world, context=(content,))
    assert result.status is ProviderStatus.SUCCESS
    assert seen == [([("calling",)], [("spent",)], [(1,)])]
    assert result.execution_id is not None
    assert rows(world.memory, "SELECT state, status FROM executions") == [("finished", "success")]


def test_no_call_when_the_commit_fails(layout: Layout, monkeypatch: pytest.MonkeyPatch) -> None:
    world = build(layout)
    content = secret_grant(world)

    def fail(self: Database, connection: sqlite3.Connection) -> None:
        raise sqlite3.OperationalError("disk full")

    monkeypatch.setattr(Database, "_commit", fail)
    with pytest.raises(StateError):
        send(world, context=(content,))
    monkeypatch.undo()
    assert world.provider.calls == []
    assert [g.grant_id for g in world.store.usable()] == ["e1"]
    assert rows(world.memory, "SELECT count(*) FROM executions") == [(0,)]
    assert rows(world.memory, "SELECT count(*) FROM decisions") == [(0,)]


def test_busy_records_nothing(layout: Layout) -> None:
    capacity = CapacityLimiter()
    assert capacity.try_reserve(CLOUD.destination_id) is not None
    world = build(layout, capacity=capacity)
    result = send(world)
    assert result.status is ProviderStatus.BUSY
    assert result.execution_id is None
    assert rows(world.memory, "SELECT count(*) FROM decisions") == [(0,)]
    task = str(rows(world.memory, "SELECT task_id FROM tasks")[0][0])
    assert world.memory.records.task_state(task) is TaskState.PENDING


def test_unwired_destination_records_nothing(layout: Layout) -> None:
    world = build(layout)
    result = send(world, destination_id="fake-telegram")
    assert result.status is ProviderStatus.UNAVAILABLE
    assert rows(world.memory, "SELECT count(*) FROM decisions") == [(0,)]


def test_invalid_request_records_nothing(layout: Layout) -> None:
    world = build(layout)
    with pytest.raises(DispatchError):
        send(world, timeout_seconds=-1.0)
    task = str(rows(world.memory, "SELECT task_id FROM tasks")[0][0])
    assert rows(world.memory, "SELECT count(*) FROM decisions") == [(0,)]
    assert world.memory.records.task_state(task) is TaskState.PENDING
    assert send(world, task_id=task).status is ProviderStatus.SUCCESS  # the attempt is unused


def test_denial_records_only_the_decision(layout: Layout) -> None:
    world = build(layout)
    with pytest.raises(DisclosureDeniedError):
        send(world, context=(item(Classification.CONFIDENTIAL),))
    assert rows(world.memory, "SELECT allowed FROM decisions") == [(0,)]
    assert rows(world.memory, "SELECT count(*) FROM executions") == [(0,)]
    assert world.provider.calls == []


def test_late_deadline_finishes_as_timeout(layout: Layout, monkeypatch: pytest.MonkeyPatch) -> None:
    from talos.forge import dispatcher

    clock = FakeClock()
    world = build(layout, clock=clock)
    content = secret_grant(world)
    original = vars(dispatcher)["derive_label"]

    def slow(*args: Any, **kwargs: Any) -> Any:
        clock.advance(10)
        return original(*args, **kwargs)

    monkeypatch.setattr(dispatcher, "derive_label", slow)
    result = send(world, context=(content,), timeout_seconds=10.0)
    assert result.status is ProviderStatus.TIMEOUT
    assert result.execution_id is not None
    assert world.provider.calls == []
    assert rows(world.memory, "SELECT state, status FROM executions") == [("finished", "timeout")]
    assert rows(world.memory, "SELECT state FROM tasks") == [("failed",)]
    assert rows(world.memory, "SELECT state FROM grants") == [("spent",)]


def test_cancellation_is_saved_as_interrupted(layout: Layout) -> None:
    world = build(layout, hanging())
    content = secret_grant(world)

    async def scenario() -> None:
        task = asyncio.create_task(world.dispatcher.dispatch(make_request(context=(content,))))
        while not world.provider.calls:
            await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(scenario())
    assert rows(world.memory, "SELECT state, status FROM executions") == [("interrupted", None)]
    assert rows(world.memory, "SELECT state FROM tasks") == [("interrupted",)]
    assert rows(world.memory, "SELECT state FROM grants") == [("spent",)]  # stays spent


def test_unsaved_outcome_returns_no_draft(layout: Layout, monkeypatch: pytest.MonkeyPatch) -> None:
    world = build(layout)
    content = secret_grant(world)
    interrupted: list[str] = []

    def fail(self: SqliteJournal, execution_id: str, outcome: AttemptOutcome) -> None:
        raise StateError("the outcome could not be saved")

    def record(self: SqliteJournal, execution_id: str) -> None:
        interrupted.append(execution_id)

    monkeypatch.setattr(SqliteJournal, "finish", fail)
    monkeypatch.setattr(SqliteJournal, "interrupt", record)
    with pytest.raises(StateError):
        send(world, context=(content,))
    assert len(world.provider.calls) == 1
    assert interrupted == []  # the attempt is left calling for the next start
    assert rows(world.memory, "SELECT state FROM executions") == [("calling",)]
    assert rows(world.memory, "SELECT state FROM grants") == [("spent",)]
    assert rows(world.memory, "SELECT count(*) FROM artifacts") == [(0,)]


def test_failed_save_leaves_the_attempt_for_the_next_start(
    layout: Layout, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The real journal, with the outcome transaction failing at commit."""
    world = build(layout)
    content = secret_grant(world)
    original = Database._commit
    commits = {"count": 0}

    def second_fails(self: Database, connection: sqlite3.Connection) -> None:
        commits["count"] += 1
        if commits["count"] == 1:  # the first commit after begin is the outcome
            raise sqlite3.OperationalError("disk full")
        original(self, connection)

    # begin has committed once the provider is running; arm the failure from inside it
    async def behaviour(request: ProviderRequest, emit: EventSink) -> object:
        monkeypatch.setattr(Database, "_commit", second_fails)
        return ProviderReply("ok")

    world.provider._behaviour = behaviour
    with pytest.raises(StateError):
        send(world, context=(content,))
    monkeypatch.undo()
    assert rows(world.memory, "SELECT state FROM executions") == [("calling",)]
    assert rows(world.memory, "SELECT state FROM tasks") == [("running",)]
    assert rows(world.memory, "SELECT state FROM grants") == [("spent",)]


def test_second_dispatch_of_a_task_is_refused(layout: Layout) -> None:
    world = build(layout)
    task = new_task()
    assert send(world, task_id=task).status is ProviderStatus.SUCCESS
    with pytest.raises(StateError):
        send(world, task_id=task)
    assert len(world.provider.calls) == 1


def test_unknown_task_is_refused_before_anything_is_spent(layout: Layout) -> None:
    world = build(layout)
    content = secret_grant(world)
    with pytest.raises(StateError):
        send(world, task_id="f" * 32, context=(content,))
    assert world.provider.calls == []
    assert [g.grant_id for g in world.store.usable()] == ["e1"]


def test_mismatched_wiring_is_refused(layout: Layout, tmp_path: Any) -> None:
    memory = memory_for(layout)
    other_state = tmp_path / "elsewhere"
    other_state.mkdir(mode=0o700)
    other = Database.open(other_state)
    try:
        other_journal = SqliteJournal(other, memory.content, memory.clock)
        for grants, journal in (
            (GrantStore(), memory.journal),  # in-memory grants cannot share the transaction
            (memory.grants, other_journal),  # a different database
        ):
            authorizer = DisclosureAuthorizer(REGISTRY, grants, clock=lambda: NOW)
            with pytest.raises(DispatchError, match="same database"):
                Dispatcher(
                    authorizer, _reader(layout), {LOCAL.destination_id: _provider()}, journal
                )
    finally:
        other.close()


def _provider() -> Any:
    from tests.fakes.provider import FakeProvider, returning

    return FakeProvider(returning(ProviderReply("x")))


def _reader(layout: Layout) -> VaultReader:
    from talos.sentinel.roots import validate_roots
    from tests.dispatch_world import MANIFEST, copy_fixtures

    copy_fixtures(layout.vault)
    roots = validate_roots(
        code=layout.code,
        vault=layout.vault,
        state=layout.state,
        config=layout.config,
        package_dir=layout.package,
    )
    return VaultReader(roots, MANIFEST)


def test_failure_after_the_commit_but_before_the_call_is_interrupted(
    layout: Layout, monkeypatch: pytest.MonkeyPatch
) -> None:
    from talos.forge import dispatcher

    world = build(layout)
    content = secret_grant(world)

    def fail(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("synthetic failure")

    monkeypatch.setattr(dispatcher, "EventRecorder", fail)
    with pytest.raises(RuntimeError):
        send(world, context=(content,))
    assert rows(world.memory, "SELECT state FROM executions") == [("interrupted",)]
    assert world.provider.calls == []


def test_dispatch_inside_an_open_transaction_is_refused(layout: Layout) -> None:
    """The attempt must be committed on its own before a call; an outer transaction could
    still roll it back after the provider ran."""
    world = build(layout)
    content = secret_grant(world)
    task = new_task()
    with pytest.raises(StateError), world.memory.database.transaction():
        send(world, task_id=task, context=(content,))
    assert world.provider.calls == []
    assert [g.grant_id for g in world.store.usable()] == ["e1"]
    assert rows(world.memory, "SELECT count(*) FROM executions") == [(0,)]
    assert world.memory.records.task_state(task) is TaskState.PENDING
