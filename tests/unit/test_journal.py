"""Attempts and outcomes: recorded before the call, saved after it, never repeated."""

import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest

from talos.errors import ConflictError, StateError
from talos.forge.contract import EventKind, ProviderEvent, ProviderStatus, Usage
from talos.forge.journal import AttemptOutcome, Authorization
from talos.memory.database import Database
from talos.memory.records import TaskState
from talos.models import Classification, ContentItem, Purpose
from talos.sentinel.authorizer import DisclosureAuthorizer
from talos.sentinel.policy import Decision, ReasonCode
from tests.builders import CLOUD, REGISTRY, exact, item, request
from tests.memory_world import START, MemoryWorld, label, memory_world

DIGEST = "d" * 64
EVENTS = (ProviderEvent(EventKind.STARTED), ProviderEvent(EventKind.FINISHED))


@pytest.fixture
def world(tmp_path: Path) -> Iterator[MemoryWorld]:
    with memory_world(tmp_path / "state") as built:
        yield built


def allowed(*, consumed: tuple[str, ...] = ()) -> Decision:
    return Decision(
        allowed=True,
        reason=ReasonCode.ALLOWED,
        destination_id=CLOUD.destination_id,
        purpose=Purpose.EXECUTION,
        content_digests=(DIGEST, "e" * 64),
        grant_ids=consumed,
        consumed_grant_ids=consumed,
    )


def denied() -> Decision:
    return Decision(
        allowed=False,
        reason=ReasonCode.EXACT_GRANT_REQUIRED,
        destination_id=CLOUD.destination_id,
        purpose=Purpose.EXECUTION,
        content_digests=(DIGEST,),
    )


def begin(world: MemoryWorld, task_id: str, decision: Decision | None = None) -> Authorization:
    return world.journal.begin(task_id, CLOUD.destination_id, lambda: decision or allowed())


def success(text: bytes = b"synthetic draft", **overrides: object) -> AttemptOutcome:
    values: dict[str, object] = {
        "status": ProviderStatus.SUCCESS,
        "events": EVENTS,
        "output": ContentItem(label=label(), content=text),
    }
    return AttemptOutcome(**{**values, **overrides})  # type: ignore[arg-type]


def rows(world: MemoryWorld, sql: str) -> list[tuple[object, ...]]:
    return world.database.query(sql)


def other_connection(world: MemoryWorld) -> sqlite3.Connection:
    return sqlite3.connect(world.state / "memory" / "talos.db")


def test_allowed_attempt_is_committed_with_spent_grant(world: MemoryWorld) -> None:
    _, task = world.goal_with_task()
    content = item(Classification.CONFIDENTIAL)
    world.grants.add(exact(content.digest))
    gate = DisclosureAuthorizer(REGISTRY, world.grants, clock=lambda: START)
    seen: list[list[tuple[object, ...]]] = []

    def decide() -> Decision:
        decision = gate.authorize(request(content))
        seen.append([])
        return decision

    authorization = world.journal.begin(task.task_id, CLOUD.destination_id, decide)
    assert authorization.execution_id is not None
    reader = other_connection(world)
    try:
        assert reader.execute("SELECT state FROM grants").fetchall() == [("spent",)]
        assert reader.execute("SELECT state FROM executions").fetchall() == [("calling",)]
        assert reader.execute("SELECT state FROM tasks").fetchall() == [("running",)]
        assert reader.execute(
            "SELECT allowed, consumed FROM decisions JOIN decision_grants USING (decision_id)"
        ).fetchall() == [(1, 1)]
    finally:
        reader.close()


def test_denial_saves_only_the_decision(world: MemoryWorld) -> None:
    _, task = world.goal_with_task()
    authorization = begin(world, task.task_id, denied())
    assert authorization.execution_id is None
    assert not authorization.decision.allowed
    assert rows(world, "SELECT allowed, reason FROM decisions") == [(0, "exact_grant_required")]
    assert rows(world, "SELECT count(*) FROM executions") == [(0,)]
    assert world.records.task_state(task.task_id) is TaskState.PENDING
    # a denial does not use the attempt
    assert begin(world, task.task_id).execution_id is not None


def unusable(world: MemoryWorld, kind: str) -> str:
    _, task = world.goal_with_task()
    if kind == "unknown":
        return "f" * 32
    if kind == "running":
        with world.database.transaction():
            world.database.execute(
                "UPDATE tasks SET state='running' WHERE task_id=?", (task.task_id,)
            )
    elif kind == "ended":
        world.records.cancel_task(task.task_id)
    elif kind == "budget":
        begin(world, task.task_id)
        with world.database.transaction():
            world.database.execute(
                "UPDATE executions SET state='interrupted', ended_at=?", (START.isoformat(),)
            )
            world.database.execute("UPDATE tasks SET state='pending'")
    elif kind == "damaged":
        digest = str(rows(world, "SELECT requirements_digest FROM tasks")[0][0])
        (world.content._directory / digest).write_bytes(b"altered")
    elif kind == "goal_damaged":
        digest = str(rows(world, "SELECT text_digest FROM goals")[0][0])
        (world.content._directory / digest).unlink()
    return task.task_id


@pytest.mark.parametrize(
    "kind", ["unknown", "running", "ended", "budget", "damaged", "goal_damaged"]
)
def test_unusable_task_is_refused_before_deciding(world: MemoryWorld, kind: str) -> None:
    task_id = unusable(world, kind)
    before = rows(world, "SELECT count(*) FROM decisions")
    called: list[bool] = []

    def decide() -> Decision:
        called.append(True)
        return allowed()

    with pytest.raises(StateError):
        world.journal.begin(task_id, CLOUD.destination_id, decide)
    assert called == []
    assert rows(world, "SELECT count(*) FROM decisions") == before


def test_failed_commit_keeps_grant_and_saves_nothing(
    world: MemoryWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, task = world.goal_with_task()
    content = item(Classification.CONFIDENTIAL)
    world.grants.add(exact(content.digest))
    gate = DisclosureAuthorizer(REGISTRY, world.grants, clock=lambda: START)

    def fail(self: Database, connection: sqlite3.Connection) -> None:
        raise sqlite3.OperationalError("disk full")

    monkeypatch.setattr(Database, "_commit", fail)
    with pytest.raises(StateError):
        world.journal.begin(
            task.task_id, CLOUD.destination_id, lambda: gate.authorize(request(content))
        )
    monkeypatch.undo()
    assert [g.grant_id for g in world.grants.usable()] == ["e1"]
    assert rows(world, "SELECT count(*) FROM decisions") == [(0,)]
    assert rows(world, "SELECT count(*) FROM executions") == [(0,)]
    assert world.records.task_state(task.task_id) is TaskState.PENDING


def finish(world: MemoryWorld, outcome: AttemptOutcome) -> str:
    _, task = world.goal_with_task()
    execution_id = begin(world, task.task_id).execution_id
    assert execution_id is not None
    world.journal.finish(execution_id, outcome)
    return execution_id


def test_success_saves_draft_and_provenance(world: MemoryWorld) -> None:
    execution_id = finish(
        world, success(usage=Usage(input_tokens=5, output_tokens=7), retry_after_seconds=None)
    )
    assert rows(world, "SELECT state, status FROM executions") == [("finished", "success")]
    assert rows(world, "SELECT state FROM tasks") == [("draft_ready",)]
    assert rows(world, "SELECT ended_at FROM tasks") != [(None,)]
    digest = str(rows(world, "SELECT digest FROM artifacts")[0][0])
    assert world.content.read(digest) == b"synthetic draft"
    assert rows(world, "SELECT position, digest FROM artifact_inputs ORDER BY position") == [
        (0, DIGEST),
        (1, "e" * 64),
    ]
    assert rows(world, "SELECT sequence, kind FROM execution_events ORDER BY sequence") == [
        (0, "started"),
        (1, "finished"),
    ]
    assert rows(
        world, "SELECT input_tokens, output_tokens, retry_after_seconds FROM observations"
    ) == [(5, 7, None)]
    assert execution_id


def test_failure_status_fails_the_task(world: MemoryWorld) -> None:
    finish(world, AttemptOutcome(status=ProviderStatus.RATE_LIMITED, retry_after_seconds=30))
    assert rows(world, "SELECT state FROM tasks") == [("failed",)]
    assert rows(world, "SELECT count(*) FROM artifacts") == [(0,)]
    assert rows(world, "SELECT retry_after_seconds FROM observations") == [(30,)]


def test_unknown_usage_stays_null(world: MemoryWorld) -> None:
    finish(world, success(usage=Usage(input_tokens=None, output_tokens=3)))
    assert rows(world, "SELECT input_tokens, output_tokens FROM observations") == [(None, 3)]
    finish(world, success(usage=None))
    assert rows(world, "SELECT input_tokens, output_tokens FROM observations")[1] == (None, None)


def test_busy_and_misplaced_output_are_refused(world: MemoryWorld) -> None:
    _, task = world.goal_with_task()
    execution_id = begin(world, task.task_id).execution_id
    assert execution_id
    for bad in (
        AttemptOutcome(status=ProviderStatus.BUSY),
        AttemptOutcome(status=ProviderStatus.SUCCESS),
        success(status=ProviderStatus.TIMEOUT),
    ):
        with pytest.raises(StateError):
            world.journal.finish(execution_id, bad)
    assert rows(world, "SELECT state FROM executions") == [("calling",)]


def test_same_outcome_twice_changes_nothing(world: MemoryWorld) -> None:
    outcome = success(usage=Usage(input_tokens=1, output_tokens=2))
    execution_id = finish(world, outcome)
    before = rows(world, "SELECT ended_at FROM executions")
    world.clock.advance(hours=1)
    world.journal.finish(execution_id, outcome)
    assert rows(world, "SELECT ended_at FROM executions") == before
    assert rows(world, "SELECT count(*) FROM execution_events") == [(2,)]
    assert rows(world, "SELECT count(*) FROM observations") == [(1,)]


def test_conflicting_outcome_is_refused(world: MemoryWorld) -> None:
    execution_id = finish(world, success())
    for different in (
        success(b"another draft"),
        AttemptOutcome(status=ProviderStatus.TIMEOUT),
        success(usage=Usage(input_tokens=9)),
    ):
        with pytest.raises(ConflictError):
            world.journal.finish(execution_id, different)
    assert rows(world, "SELECT status FROM executions") == [("success",)]


def test_second_open_attempt_is_refused(world: MemoryWorld) -> None:
    _, task = world.goal_with_task()
    assert begin(world, task.task_id).execution_id
    with pytest.raises(StateError):
        begin(world, task.task_id)
    assert rows(world, "SELECT count(*) FROM executions") == [(1,)]


def test_failed_outcome_save_leaves_calling(
    world: MemoryWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, task = world.goal_with_task()
    execution_id = begin(world, task.task_id).execution_id
    assert execution_id

    def fail(self: Database, connection: sqlite3.Connection) -> None:
        raise sqlite3.OperationalError("disk full")

    monkeypatch.setattr(Database, "_commit", fail)
    with pytest.raises(StateError):
        world.journal.finish(execution_id, success())
    monkeypatch.undo()
    assert rows(world, "SELECT state FROM executions") == [("calling",)]
    assert rows(world, "SELECT state FROM tasks") == [("running",)]
    assert rows(world, "SELECT count(*) FROM artifacts") == [(0,)]


def test_interrupt_is_repeatable(world: MemoryWorld) -> None:
    _, task = world.goal_with_task()
    execution_id = begin(world, task.task_id).execution_id
    assert execution_id
    world.journal.interrupt(execution_id)
    before = rows(world, "SELECT ended_at FROM executions")
    world.clock.advance(hours=1)
    world.journal.interrupt(execution_id)
    assert rows(world, "SELECT ended_at FROM executions") == before
    assert rows(world, "SELECT state FROM tasks") == [("interrupted",)]
    with pytest.raises(ConflictError):
        world.journal.finish(execution_id, success())
    with pytest.raises(StateError):
        world.journal.interrupt("f" * 32)


def test_a_finished_attempt_cannot_be_interrupted(world: MemoryWorld) -> None:
    execution_id = finish(world, success())
    with pytest.raises(ConflictError):
        world.journal.interrupt(execution_id)
    assert rows(world, "SELECT state FROM tasks") == [("draft_ready",)]


def test_content_never_reaches_the_database(world: MemoryWorld, tmp_path: Path) -> None:
    marker = b"synthetic-marker-91c"
    finish(world, success(marker))
    world.database.close()
    for path in (world.state / "memory").glob("talos.db*"):
        assert marker not in path.read_bytes()
    assert any(
        marker in (world.content._directory / d).read_bytes()
        for d in map(str, [p.name for p in world.content._directory.iterdir()])
    )


def test_begin_and_finish_refuse_to_join_an_open_transaction(world: MemoryWorld) -> None:
    _, task = world.goal_with_task()
    with pytest.raises(StateError), world.database.transaction():
        begin(world, task.task_id)
    assert rows(world, "SELECT count(*) FROM decisions") == [(0,)]
    execution_id = begin(world, task.task_id).execution_id
    assert execution_id
    with pytest.raises(StateError), world.database.transaction():
        world.journal.finish(execution_id, success())
    assert rows(world, "SELECT state FROM executions") == [("calling",)]


def test_same_bytes_with_a_different_label_is_a_conflict(world: MemoryWorld) -> None:
    execution_id = finish(world, success())
    for different in (
        label(Classification.CONFIDENTIAL),
        label(domains=("career",)),
        label(categories=("contacts",)),
    ):
        replay = success(output=ContentItem(label=different, content=b"synthetic draft"))
        with pytest.raises(ConflictError):
            world.journal.finish(execution_id, replay)
    world.journal.finish(execution_id, success())  # the identical outcome is still accepted
