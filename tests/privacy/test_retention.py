"""Manual purge: expired content first, then expired history. Unfinished work is kept."""

from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import pytest

from talos.errors import StateError
from talos.forge.contract import ProviderStatus
from talos.forge.journal import AttemptOutcome
from talos.memory.content import ContentStore
from talos.memory.records import TaskState
from talos.memory.retention import PurgeReport, purge
from talos.models import ContentItem
from talos.sentinel.policy import Decision, ReasonCode
from tests.memory_world import (
    CRITERIA,
    GOAL_TEXT,
    REQUIREMENTS,
    START,
    MemoryWorld,
    label,
    make_goal,
    make_task,
    memory_world,
)

CONTENT_AGE = timedelta(days=30)
HISTORY_AGE = timedelta(days=180)


@pytest.fixture
def world(tmp_path: Path) -> Iterator[MemoryWorld]:
    with memory_world(tmp_path / "state") as built:
        yield built


def ended_goal(
    world: MemoryWorld, text: bytes = GOAL_TEXT, *, finish: bool = False
) -> tuple[str, str]:
    """A goal whose only task was cancelled (or finished with a draft) at the current time."""
    goal = make_goal()
    world.records.create_goal(goal, text)
    task = make_task(goal.goal_id)
    world.records.create_task(task, REQUIREMENTS, CRITERIA)
    if finish:
        decision = Decision(
            allowed=True,
            reason=ReasonCode.ALLOWED,
            destination_id="fake-cloud",
            content_digests=("a" * 64,),
        )
        authorization = world.journal.begin(task.task_id, "fake-cloud", lambda: decision)
        assert authorization.execution_id
        world.journal.finish(
            authorization.execution_id,
            AttemptOutcome(
                status=ProviderStatus.SUCCESS,
                output=ContentItem(label=label(), content=b"synthetic draft to purge"),
            ),
        )
    else:
        world.records.cancel_task(task.task_id)
    return goal.goal_id, task.task_id


def purge_at(world: MemoryWorld, offset: timedelta) -> PurgeReport:
    return purge(world.database, world.content, START + offset, CONTENT_AGE, HISTORY_AGE)


def counts(world: MemoryWorld) -> tuple[int, int]:
    goals = int(str(world.database.query("SELECT count(*) FROM goals")[0][0]))
    return goals, len(world.content.digests())


def test_boundaries(world: MemoryWorld) -> None:
    ended_goal(world)
    one = timedelta(seconds=1)
    assert purge_at(world, CONTENT_AGE - one) == PurgeReport(0, 0)
    assert counts(world) == (1, 3)
    report = purge_at(world, CONTENT_AGE)
    assert report == PurgeReport(content_removed=3, goals_removed=0)
    assert counts(world) == (1, 0)
    assert purge_at(world, HISTORY_AGE - one) == PurgeReport(0, 0)
    assert counts(world) == (1, 0)
    assert purge_at(world, HISTORY_AGE) == PurgeReport(0, 1)
    assert counts(world) == (0, 0)
    assert world.database.query("SELECT count(*) FROM content") == [(0,)]


def test_unfinished_goals_are_kept(world: MemoryWorld) -> None:
    pending_goal = make_goal()
    world.records.create_goal(pending_goal, b"pending goal")
    world.records.create_task(make_task(pending_goal.goal_id), b"r1", b"c1")
    running_goal = make_goal()
    world.records.create_goal(running_goal, b"running goal")
    running = make_task(running_goal.goal_id)
    world.records.create_task(running, b"r2", b"c2")
    with world.database.transaction():
        world.database.execute(
            "UPDATE tasks SET state='running' WHERE task_id=?", (running.task_id,)
        )
    interrupted_goal = make_goal()
    world.records.create_goal(interrupted_goal, b"interrupted goal")
    interrupted = make_task(interrupted_goal.goal_id)
    world.records.create_task(interrupted, b"r3", b"c3")
    with world.database.transaction():
        world.database.execute(
            "UPDATE tasks SET state='interrupted' WHERE task_id=?", (interrupted.task_id,)
        )
    empty = make_goal()
    world.records.create_goal(empty, b"goal without tasks")
    mixed = make_goal()
    world.records.create_goal(mixed, b"mixed goal")
    done = make_task(mixed.goal_id)
    world.records.create_task(done, b"r4", b"c4")
    world.records.cancel_task(done.task_id)
    world.records.create_task(make_task(mixed.goal_id), b"r5", b"c5")
    before = counts(world)
    assert purge_at(world, timedelta(days=3650)) == PurgeReport(0, 0)
    assert counts(world) == before == (5, len(world.content.digests()))
    assert all(world.content.intact(d) for d in world.content.digests())


def test_goal_waiting_for_owner_is_never_purged(world: MemoryWorld) -> None:
    goal = make_goal()
    world.records.create_goal(goal, b"synthetic waiting goal")
    task = make_task(goal.goal_id)
    world.records.create_task(task, REQUIREMENTS, CRITERIA)
    with world.database.transaction():
        world.database.execute(
            "UPDATE tasks SET state='draft_ready', acceptance='awaiting_owner',"
            " ended_at=? WHERE task_id=?",
            (START.isoformat(), task.task_id),
        )
    assert purge_at(world, timedelta(days=3650)).goals_removed == 0
    assert world.database.query("SELECT count(*) FROM goals WHERE goal_id=?", (goal.goal_id,)) == [
        (1,)
    ]


def test_purge_records_pending_workspace_cleanup(world: MemoryWorld, tmp_path: Path) -> None:
    goal_id, _ = ended_goal(world)
    goal_dir = tmp_path / "state" / "workspace" / goal_id
    (goal_dir / ".git").mkdir(parents=True)
    report = purge_at(world, timedelta(days=400))
    assert report.goals_removed == 1
    assert world.database.query(
        "SELECT goal_id FROM workspace_cleanups WHERE goal_id=?", (goal_id,)
    ) == [(goal_id,)]


def test_shared_content_stays(world: MemoryWorld) -> None:
    ended_goal(world, b"shared goal text")
    world.clock.advance(days=20)
    ended_goal(world, b"shared goal text")  # same bytes, ended 20 days later
    assert purge_at(world, timedelta(days=35)).goals_removed == 0
    digest = str(world.database.query("SELECT text_digest FROM goals")[0][0])
    assert digest in world.content.digests()  # the newer goal still needs it
    assert world.database.query("SELECT removed_at FROM content WHERE digest = ?", (digest,)) == [
        (None,)
    ]
    purge_at(world, timedelta(days=55))
    assert digest not in world.content.digests()


def test_grants_are_kept(world: MemoryWorld) -> None:
    from talos.models import Classification
    from tests.builders import exact, item

    goal_id, _ = ended_goal(world)
    content = item(Classification.CONFIDENTIAL)
    world.grants.add(exact(content.digest, grant_id="kept"))
    world.grants.consume(["kept"])
    world.grants.add(exact(content.digest, grant_id="unused"))
    purge_at(world, timedelta(days=400))
    assert world.database.query("SELECT count(*) FROM goals WHERE goal_id=?", (goal_id,)) == [(0,)]
    assert world.database.query("SELECT grant_id, state FROM grants ORDER BY grant_id") == [
        ("kept", "spent"),
        ("unused", "usable"),
    ]


def test_purge_twice(world: MemoryWorld) -> None:
    ended_goal(world)
    first = purge_at(world, timedelta(days=400))
    assert first.goals_removed == 1
    assert purge_at(world, timedelta(days=400)) == PurgeReport(0, 0)


def test_goal_with_attempts_is_deleted_completely(world: MemoryWorld) -> None:
    ended_goal(world, finish=True)
    assert world.database.query("SELECT count(*) FROM artifacts") == [(1,)]
    purge_at(world, timedelta(days=400))
    for table in (
        "goals",
        "tasks",
        "dependencies",
        "decisions",
        "decision_digests",
        "decision_grants",
        "executions",
        "execution_events",
        "artifacts",
        "artifact_inputs",
        "observations",
        "content",
    ):
        assert world.database.query(f"SELECT count(*) FROM {table}") == [(0,)], table  # noqa: S608
    assert world.content.digests() == ()
    assert world.database.problems() == ()


def test_interrupted_purge_completes_later(
    world: MemoryWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    ended_goal(world)
    original = ContentStore.remove
    calls = {"count": 0}

    def fail_second(self: ContentStore, digest: str) -> None:
        calls["count"] += 1
        if calls["count"] == 2:
            raise StateError("content could not be removed")
        original(self, digest)

    monkeypatch.setattr(ContentStore, "remove", fail_second)
    with pytest.raises(StateError):
        purge_at(world, timedelta(days=40))
    monkeypatch.undo()
    marked = world.database.query("SELECT count(*) FROM content WHERE removed_at IS NOT NULL")
    assert marked == [(3,)]  # marked first, so nothing is reported as damaged
    assert len(world.content.digests()) == 2
    report = purge_at(world, timedelta(days=40))
    assert report.content_removed == 2
    assert world.content.digests() == ()


def test_purged_content_is_not_damaged(world: MemoryWorld) -> None:
    from talos.memory.recovery import damaged_content

    ended_goal(world)
    purge_at(world, timedelta(days=40))
    assert damaged_content(world.database, world.content) == ()
    assert world.records.task_state(
        str(world.database.query("SELECT task_id FROM tasks")[0][0])
    ) is (TaskState.CANCELLED)


def test_naive_time_is_refused(world: MemoryWorld) -> None:
    ended_goal(world)
    with pytest.raises(StateError):
        purge(world.database, world.content, (START + timedelta(days=400)).replace(tzinfo=None))
    assert counts(world)[0] == 1


def test_recreating_purged_text_stores_it_again(world: MemoryWorld) -> None:
    ended_goal(world)
    purge_at(world, timedelta(days=40))
    ended_goal(world)  # same synthetic text again
    assert all(world.content.intact(d) for d in world.content.digests())
    assert len(world.content.digests()) == 3


def test_purge_keeps_and_removes_review_content(world: MemoryWorld) -> None:
    """Check specs and corrections follow their goal like any other content."""
    _, task_id = ended_goal(world, finish=True)
    execution = str(world.database.query("SELECT execution_id FROM executions")[0][0])
    with world.database.transaction():
        checks = world.records._save_content(b"synthetic check spec")
        corrections = world.records._save_content(b"synthetic corrections")
        world.database.execute(
            "UPDATE tasks SET checks_digest = ? WHERE task_id = ?", (checks, task_id)
        )
        world.database.execute(
            "INSERT INTO verifications (verification_id, task_id, execution_id, digest, level,"
            " round, checks, review_task, verdict, reviewer_execution, reviewer_vendor,"
            " criteria_passed, criteria_failed, criteria_unclear, corrections_digest,"
            " decided_at, created_at) VALUES (?, ?, ?, ?, 'independent', 0, 'passed', ?,"
            " 'fail', ?, 'c', 0, 1, 0, ?, ?, ?)",
            ("e" * 32, task_id, execution, "a" * 64, task_id, execution, corrections,
             START.isoformat(), START.isoformat()),
        )  # fmt: skip
    purge_at(world, CONTENT_AGE - timedelta(seconds=1))
    assert {checks, corrections} <= set(world.content.digests())
    purge_at(world, CONTENT_AGE)
    assert not {checks, corrections} & set(world.content.digests())


# -- messaging records (Phase 7) ----------------------------------------------------------------

MESSAGING_AGE = timedelta(days=7)


def test_messaging_retention(world: MemoryWorld) -> None:
    from talos.memory.messaging import MessagingStore
    from talos.memory.retention import purge_messaging

    messaging = MessagingStore(world.database, world.clock)
    with world.database.transaction():
        sent = messaging.enqueue(4242, "status", "{}")
        failed = messaging.enqueue(4242, "status", "{}")
        waiting = messaging.enqueue(4242, "status", "{}")
        messaging.record(1, "message", "handled", sent)
        messaging.record(2, "ignored", "ignored", None)
        messaging.advance(3)
    messaging.mark_sent(sent)
    messaging.mark_failed(failed)
    world.clock.advance(days=7, seconds=-1)
    with world.database.transaction():
        fresh = messaging.enqueue(4242, "status", "{}")
        messaging.record(3, "message", "handled", fresh)
        messaging.advance(4)
    messaging.mark_sent(fresh)

    assert purge_messaging(world.database, world.clock(), MESSAGING_AGE) == 0
    world.clock.advance(seconds=1)
    assert purge_messaging(world.database, world.clock(), MESSAGING_AGE) == 4
    assert world.database.query("SELECT update_id FROM telegram_updates") == [(3,)]
    assert world.database.query("SELECT outbox_id FROM telegram_outbox ORDER BY outbox_id") == [
        (waiting,),
        (fresh,),
    ]
    # The polling offset is kept apart from the receipts: purging never moves it back.
    assert messaging.next_offset() == 5
    assert purge_messaging(world.database, world.clock(), MESSAGING_AGE) == 0


def test_state_purge_includes_messaging(world: MemoryWorld) -> None:
    from talos.memory.messaging import MessagingStore

    messaging = MessagingStore(world.database, world.clock)
    with world.database.transaction():
        messaging.record(1, "ignored", "ignored", None)
    world.clock.advance(days=8)
    report = purge(world.database, world.content, world.clock())
    assert report.messages_removed == 1
    assert world.database.query("SELECT count(*) FROM telegram_updates") == [(0,)]
