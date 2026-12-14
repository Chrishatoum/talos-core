"""Manual purge of expired content and history. Nothing here runs unless the owner asks.

A goal has ended when it has tasks and every one of them is ``draft_ready``, ``cancelled`` or
``abandoned``; it ended when the last of them did. Unfinished goals, and goals with an
interrupted task, are never touched. Spent and revoked grant ids are kept for good.
Telegram receipts, and outbox rows that were sent or failed, are kept for seven days; an
outbox row still waiting to be sent is never removed, and the polling offset is kept apart.
Deleted content is not securely erased: copies may remain on disk or in backups.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta

from talos.errors import StateError
from talos.memory.content import ContentStore
from talos.memory.database import Database
from talos.memory.records import parse_time

CONTENT_AGE = timedelta(days=30)
HISTORY_AGE = timedelta(days=180)
MESSAGING_AGE = timedelta(days=7)
_ENDED = frozenset({"draft_ready", "cancelled", "abandoned"})
_WAITING_FOR_OWNER = frozenset(
    {"awaiting_owner", "review_failed", "review_inconclusive", "review_incomplete"}
)


@dataclass(frozen=True)
class PurgeReport:
    content_removed: int
    """Content files deleted by this run."""
    goals_removed: int
    messages_removed: int = 0
    """Telegram receipts and finished outbox rows removed."""


def _ended_goals(database: Database) -> dict[str, datetime]:
    state: dict[str, tuple[bool, datetime | None]] = {}
    for goal_id, task_state, ended_at, acceptance, wait_reason in database.query(
        "SELECT goal_id, state, ended_at, acceptance, wait_reason FROM tasks"
    ):
        done, latest = state.get(str(goal_id), (True, None))
        if str(task_state) not in _ENDED or ended_at is None:
            state[str(goal_id)] = (False, latest)
            continue
        if str(task_state) == "draft_ready" and str(acceptance) in _WAITING_FOR_OWNER:
            state[str(goal_id)] = (False, latest)
            continue
        open_request = database.query(
            "SELECT 1 FROM review_requests WHERE task_id IN"
            " (SELECT task_id FROM tasks WHERE goal_id = ?) AND state = 'open' LIMIT 1",
            (str(goal_id),),
        )
        if open_request:
            state[str(goal_id)] = (False, latest)
            continue
        if str(wait_reason) == "awaiting_approval":
            state[str(goal_id)] = (False, latest)
            continue
        moment = parse_time(ended_at)
        state[str(goal_id)] = (done, moment if latest is None else max(latest, moment))
    return {goal: latest for goal, (done, latest) in state.items() if done and latest is not None}


def _digests_by_goal(database: Database) -> dict[str, set[str]]:
    found: dict[str, set[str]] = {}
    queries = (
        "SELECT goal_id, text_digest FROM goals",
        "SELECT goal_id, requirements_digest FROM tasks",
        "SELECT goal_id, criteria_digest FROM tasks",
        "SELECT goal_id, checks_digest FROM tasks WHERE checks_digest IS NOT NULL",
        "SELECT t.goal_id, v.corrections_digest FROM verifications v"
        " JOIN tasks t ON t.task_id = v.task_id WHERE v.corrections_digest IS NOT NULL",
        "SELECT t.goal_id, a.digest FROM artifacts a"
        " JOIN executions e ON e.execution_id = a.execution_id"
        " JOIN tasks t ON t.task_id = e.task_id",
    )
    for sql in queries:
        for goal_id, digest in database.query(sql):
            found.setdefault(str(goal_id), set()).add(str(digest))
    return found


def purge(
    database: Database,
    content: ContentStore,
    now: datetime,
    content_age: timedelta = CONTENT_AGE,
    history_age: timedelta = HISTORY_AGE,
) -> PurgeReport:
    """Remove expired content first, then expired history. Safe to repeat or to rerun
    after a failure."""
    if now.tzinfo is None or now.utcoffset() is None:
        raise StateError("the purge time must be timezone-aware")
    ended = _ended_goals(database)
    references = _digests_by_goal(database)
    every_goal = {str(row[0]) for row in database.query("SELECT goal_id FROM goals")}
    old_content = {goal for goal, moment in ended.items() if now - moment >= content_age}
    old_history = {goal for goal, moment in ended.items() if now - moment >= history_age}
    in_use = {d for goal in every_goal - old_content for d in references.get(goal, ())}
    expired = {d for goal in old_content for d in references.get(goal, ())} - in_use
    marked = now.isoformat()
    with database.transaction():
        for digest in sorted(expired):
            database.execute(
                "UPDATE content SET removed_at = ? WHERE digest = ? AND removed_at IS NULL",
                (marked, digest),
            )
    # Marked first, so a failure while deleting files never reports them as damaged and a
    # rerun finishes the job.
    removed = {
        str(row[0])
        for row in database.query("SELECT digest FROM content WHERE removed_at IS NOT NULL")
    }
    deleted = 0
    for digest in content.digests():
        if digest in removed:
            content.remove(digest)
            deleted += 1
    with database.transaction():
        for goal_id in sorted(old_history):
            database.execute(
                "INSERT INTO workspace_cleanups (goal_id, requested_at)"
                " VALUES (?, ?) ON CONFLICT(goal_id) DO UPDATE SET"
                " requested_at = excluded.requested_at",
                (goal_id, marked),
            )
            database.execute("DELETE FROM goals WHERE goal_id = ?", (goal_id,))
        database.execute(
            "DELETE FROM content WHERE removed_at IS NOT NULL"
            " AND digest NOT IN (SELECT text_digest FROM goals)"
            " AND digest NOT IN (SELECT requirements_digest FROM tasks)"
            " AND digest NOT IN (SELECT criteria_digest FROM tasks)"
            " AND digest NOT IN (SELECT digest FROM artifacts)"
            " AND digest NOT IN (SELECT checks_digest FROM tasks WHERE checks_digest IS NOT NULL)"
            " AND digest NOT IN (SELECT corrections_digest FROM verifications"
            " WHERE corrections_digest IS NOT NULL)"
        )
    return PurgeReport(
        content_removed=deleted,
        goals_removed=len(old_history),
        messages_removed=purge_messaging(database, now),
    )


def purge_messaging(database: Database, now: datetime, age: timedelta = MESSAGING_AGE) -> int:
    """Remove receipts older than ``age`` and outbox rows sent or failed longer ago.
    Telegram keeps an unconfirmed update for 24 hours, so an older receipt cannot meet a
    redelivery; the durable offset in ``telegram_state`` is never touched."""
    if now.tzinfo is None or now.utcoffset() is None:
        raise StateError("the purge time must be timezone-aware")
    cutoff = now - age
    removed = 0
    with database.transaction():
        for update_id, received in database.query(
            "SELECT update_id, received_at FROM telegram_updates"
        ):
            if parse_time(received) <= cutoff:
                database.execute("DELETE FROM telegram_updates WHERE update_id = ?", (update_id,))
                removed += 1
        for outbox_id, ended in database.query(
            "SELECT outbox_id, coalesce(sent_at, failed_at) FROM telegram_outbox"
            " WHERE sent_at IS NOT NULL OR failed_at IS NOT NULL"
        ):
            if parse_time(ended) <= cutoff:
                database.execute("DELETE FROM telegram_outbox WHERE outbox_id = ?", (outbox_id,))
                removed += 1
    return removed
