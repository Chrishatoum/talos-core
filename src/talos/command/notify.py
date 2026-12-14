"""Owner notifications: grouped per goal, throttled, and free of content (Task 8).

Each work task's notable state is compared with the last one announced. Changes are held for
a 10-second window per goal and sent as one message; progress (started, revising) goes at
most once a minute per goal; after 30 messages in an hour the rest are counted and sent as a
summary. A change is marked announced in the same transaction that queues its message, so a
restart neither repeats nor loses one.
"""

from datetime import datetime, timedelta
from typing import Any

from talos.command.messages import LIST_LIMIT, Template, encode
from talos.memory.database import Database
from talos.memory.messaging import MessagingStore
from talos.memory.records import parse_time, timestamp
from talos.memory.scheduling import SchedulingStore, TaskFacts, WaitReason
from talos.nexus.status import task_status
from talos.sentinel.authorizer import Clock

_WAITING = ("awaiting_owner", "review_failed", "review_inconclusive", "review_incomplete")
_BLOCKING = frozenset(
    {
        WaitReason.AWAITING_APPROVAL,
        WaitReason.POLICY_BLOCKED,
        WaitReason.INPUT_TOO_LARGE,
        WaitReason.NO_DESTINATION,
        WaitReason.CONTENT_DAMAGED,
        WaitReason.DEPENDENCY_UNRESOLVED,
    }
)
_PROGRESS = ("started", "revising")
_SILENT = "stopped"
_ROUTINE = (*_PROGRESS, "completed")


def signature(facts: TaskFacts) -> str | None:
    """The notable state of a work task, or ``None`` when nothing is worth saying."""
    state = facts.state.value
    revising = facts.revision_round > 0
    if state == "running":
        return f"revising_{facts.revision_round}" if revising else "started"
    if state == "pending":
        if facts.wait_reason in _BLOCKING:
            return f"blocked_{facts.wait_reason}"
        return f"revising_{facts.revision_round}" if revising else None
    if state == "draft_ready":
        if facts.acceptance in _WAITING:
            return f"approval_{facts.acceptance}_{facts.owner_decision or 'open'}"
        if facts.acceptance == "accepted":
            return "completed"
        if facts.reviewer_waiting in _BLOCKING:
            return f"blocked_review_{facts.reviewer_waiting}"
        return None
    if state in ("failed", "interrupted"):
        return "failed"
    return _SILENT


def _event(sig: str) -> str:
    return sig.split("_", 1)[0]


class Notifier:
    def __init__(
        self,
        database: Database,
        messaging: MessagingStore,
        scheduling: SchedulingStore,
        clock: Clock,
        chat_id: int,
        *,
        owner_id: str,
        window: timedelta = timedelta(seconds=10),
        progress_interval: timedelta = timedelta(minutes=1),
        hourly_cap: int = 30,
    ) -> None:
        self._db = database
        self._messaging = messaging
        self._scheduling = scheduling
        self._clock = clock
        self._chat = chat_id
        self._owner = owner_id
        self._window = window
        self._progress = progress_interval
        self._cap = hourly_cap
        self._first_seen: dict[str, datetime] = {}
        self._last_progress: dict[str, datetime] = {}
        self._held_back = 0

    def tick(self) -> int:
        """Look for changes and send what is due. Returns the number of messages queued."""
        now = self._clock()
        changes = self._changes()
        for goal in changes:
            self._first_seen.setdefault(goal, now)
        for goal in list(self._first_seen):
            if goal not in changes:
                del self._first_seen[goal]
        # A held-back summary takes a freed slot before new routine events.
        queued = self._summary(now)
        for goal, tasks in sorted(changes.items()):
            if now - self._first_seen[goal] < self._window:
                continue
            progress_only = all(_event(sig) in _PROGRESS for _, sig, _ in tasks)
            last = self._last_progress.get(goal)
            if progress_only and last is not None and now - last < self._progress:
                continue
            if self._send(goal, tasks, now):
                queued += 1
            del self._first_seen[goal]
            if progress_only:
                self._last_progress[goal] = now
        queued += self._summary(now)
        return queued

    def _changes(self) -> dict[str, list[tuple[str, str, TaskFacts]]]:
        rows = self._db.query(
            "SELECT t.task_id, n.status FROM tasks t JOIN goals g ON g.goal_id = t.goal_id"
            " LEFT JOIN telegram_notified n ON n.task_id = t.task_id"
            " WHERE g.owner_id = ? AND t.kind = 'work' AND (n.status IS NULL OR n.status != ?)"
            " ORDER BY t.created_at, t.rowid",
            (self._owner, _SILENT),
        )
        changes: dict[str, list[tuple[str, str, TaskFacts]]] = {}
        for task_id, announced in rows:
            facts = self._scheduling.facts(str(task_id))
            sig = signature(facts)
            if sig is None or sig == announced:
                continue
            changes.setdefault(facts.goal_id, []).append((str(task_id), sig, facts))
        return changes

    def _send(self, goal: str, tasks: list[tuple[str, str, TaskFacts]], now: datetime) -> bool:
        loud = [(task, sig, facts) for task, sig, facts in tasks if sig != _SILENT]
        with self._db.transaction(outermost=True):
            for task, sig, _ in tasks:
                self._mark(task, sig)
            if not loud:
                return False
            # Only routine events count against the cap; approvals, failures and blocks always
            # go out, so a busy hour never buries a decision the owner has to make.
            routine = all(_event(sig) in _ROUTINE for _, sig, _ in loud)
            if routine and self._sent_last_hour(now) >= self._cap:
                self._held_back += len(loud)
                return False
            entries = [self._entry(task, sig, facts) for task, sig, facts in loud]
            params = {
                "goal_id": goal,
                "entries": entries[:LIST_LIMIT],
                "more": max(0, len(entries) - LIST_LIMIT),
            }
            self._messaging.enqueue(
                self._chat, Template.EVENTS.value, encode(Template.EVENTS, params)
            )
        return True

    def _summary(self, now: datetime) -> int:
        if not self._held_back or self._sent_last_hour(now) >= self._cap:
            return 0
        counts = dict.fromkeys(("owner", "running", "failed"), 0)
        for state, acceptance in self._db.query(
            "SELECT t.state, t.acceptance FROM tasks t JOIN goals g USING (goal_id)"
            " WHERE g.owner_id = ? AND t.kind = 'work'",
            (self._owner,),
        ):
            if state == "draft_ready" and acceptance in _WAITING:
                counts["owner"] += 1
            elif state in ("running", "failed"):
                counts[str(state)] += 1
        params = {
            "events": self._held_back,
            "waiting_for_owner": counts["owner"],
            "running": counts["running"],
            "failed": counts["failed"],
        }
        with self._db.transaction(outermost=True):
            self._messaging.enqueue(
                self._chat, Template.SUMMARY.value, encode(Template.SUMMARY, params)
            )
        self._held_back = 0
        return 1

    def _sent_last_hour(self, now: datetime) -> int:
        since = timestamp(lambda: now - timedelta(hours=1))
        rows = self._db.query(
            "SELECT created_at FROM telegram_outbox WHERE template IN ('events', 'summary')"
            " AND created_at >= ?",
            (since,),
        )
        return sum(1 for (created,) in rows if parse_time(str(created)) > now - timedelta(hours=1))

    def _mark(self, task_id: str, sig: str) -> None:
        self._db.execute(
            "INSERT INTO telegram_notified (task_id, status, notified_at) VALUES (?, ?, ?)"
            " ON CONFLICT (task_id) DO UPDATE SET status = excluded.status,"
            " notified_at = excluded.notified_at",
            (task_id, sig if len(sig) <= 40 else sig[:40], timestamp(self._clock)),
        )

    def _entry(self, task_id: str, sig: str, facts: TaskFacts) -> dict[str, Any]:
        entry: dict[str, Any] = {
            "task_id": task_id,
            "event": _event(sig),
            "status": task_status(facts, lambda destination: False, None),
        }
        if entry["event"] in ("approval", "completed"):
            counts = self._db.query(
                "SELECT v.criteria_passed, v.criteria_failed, v.criteria_unclear"
                " FROM verifications v JOIN executions e ON e.execution_id = v.execution_id"
                " WHERE v.task_id = ? AND v.criteria_passed IS NOT NULL"
                " ORDER BY e.attempt DESC LIMIT 1",
                (task_id,),
            )
            if counts:
                passed, failed, unclear = (int(str(n)) for n in counts[0])
                entry["criteria"] = f"{passed}/{passed + failed + unclear} criteria passed"
        if entry["event"] == "approval":
            request = self._db.query(
                "SELECT request_id, digest, expires_at FROM review_requests WHERE task_id = ?"
                " AND state = 'open' AND presented_locally_at IS NOT NULL",
                (task_id,),
            )
            overridden = facts.acceptance != "awaiting_owner"
            if request and not overridden and parse_time(str(request[0][2])) > self._clock():
                entry["request_id"] = str(request[0][0])
                entry["code"] = str(request[0][1])[:12]
        return entry
