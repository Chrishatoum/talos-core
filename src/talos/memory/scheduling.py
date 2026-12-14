"""Scheduling state in the database: task facts, waiting reasons, routing decisions,
destination pauses, cancellation and owner decisions.

Nothing here retries work, and nothing deletes drafts, attempts, decisions or events.
"""

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Literal

from talos.council.levels import ReviewLevel
from talos.errors import ConflictError, StateError
from talos.memory.approvals import supersede_requests
from talos.memory.content import ContentStore
from talos.memory.database import Database
from talos.memory.records import TaskState, label_from, parse_time, timestamp
from talos.memory.verification import LEVEL
from talos.models import ContentItem, ContentLabel, StrictModel
from talos.sentinel.authorizer import Clock

_UNFINISHED = ("pending", "running", "failed", "interrupted")
"""States a cancellation can still change. Ended tasks are never touched."""


class WaitReason(StrEnum):
    DEPENDENCIES = "dependencies"
    DEPENDENCY_UNRESOLVED = "dependency_unresolved"
    DEPENDENCY_UNVERIFIED = "dependency_unverified"
    CONTENT_DAMAGED = "content_damaged"
    AWAITING_APPROVAL = "awaiting_approval"
    POLICY_BLOCKED = "policy_blocked"
    INPUT_TOO_LARGE = "input_too_large"
    NO_DESTINATION = "no_destination"
    DESTINATION_PAUSED = "destination_paused"
    CAPACITY = "capacity"


NAMES_DESTINATION = frozenset(
    {WaitReason.AWAITING_APPROVAL, WaitReason.DESTINATION_PAUSED, WaitReason.CAPACITY}
)


class InputDraft(StrictModel):
    """The draft of one declared input. ``digest`` is ``None`` until that task has one."""

    task_id: str
    digest: str | None
    label: ContentLabel | None
    intact: bool
    execution_id: str | None = None
    """The attempt that produced the draft, recorded as a source when it is sent."""


class TaskFacts(StrictModel):
    task_id: str
    goal_id: str
    role: str
    label: ContentLabel
    state: TaskState
    priority: int
    scope: frozenset[str]
    created_at: datetime
    ready_since: datetime | None
    wait_reason: WaitReason | None
    wait_destination: str | None
    cancel_requested: bool
    own_content_intact: bool
    dependencies: tuple[tuple[str, TaskState], ...]
    inputs: tuple[InputDraft, ...]
    kind: Literal["work", "review"] = "work"
    reviews_execution: str | None = None
    """For a review task: the exact draft version it reviews."""
    unverified: tuple[str, ...] = ()
    """Dependencies with a draft that is not accepted (D-047)."""
    acceptance: str = "drafting"
    level: ReviewLevel = ReviewLevel.NONE
    revision_round: int = 0
    reviewer_waiting: WaitReason | None = None
    """For a writer under review: why its review task waits, if it does."""
    owner_version: bool = False
    """The current version is the owner's edit (D-052)."""
    owner_decision: Literal["approved", "overridden", "rejected"] | None = None
    """The owner's decision on the current version; ``overridden`` is an approval that
    overrode a failed, inconclusive or incomplete review (F2)."""
    verified: bool = False
    """An independent review of the current version passed."""


class DestinationState(StrictModel):
    destination_id: str
    state: Literal["cooling", "paused"]
    until: datetime | None
    reason: str


@dataclass(frozen=True)
class CancelOutcome:
    cancelled: tuple[str, ...]
    """Tasks that are now ``cancelled``."""
    cancelling: tuple[str, ...]
    """Running tasks with a cancellation request: their workers must still be stopped."""


class SchedulingStore:
    def __init__(self, database: Database, content: ContentStore, clock: Clock) -> None:
        self._db = database
        self._content = content
        self._clock = clock

    # -- facts ----------------------------------------------------------------------------

    def pending(self) -> tuple[TaskFacts, ...]:
        rows = self._db.query(
            "SELECT task_id FROM tasks WHERE state = 'pending' ORDER BY created_at, task_id"
        )
        return tuple(self.facts(str(row[0])) for row in rows)

    def facts(self, task_id: str) -> TaskFacts:
        rows = self._db.query(
            "SELECT t.goal_id, t.role, t.classification, t.domains, t.categories, t.state,"  # noqa: S608
            " g.priority, g.scope, t.created_at, t.ready_since, t.wait_reason,"
            " t.wait_destination, t.cancel_requested_at, t.requirements_digest,"
            " t.criteria_digest, g.text_digest, t.kind, t.reviews_execution, t.acceptance,"
            " " + LEVEL + ", t.revision_round"
            " FROM tasks t JOIN goals g ON g.goal_id = t.goal_id WHERE t.task_id = ?",
            (task_id,),
        )
        if not rows:
            raise StateError("the task does not exist")
        (goal_id, role, level, domains, categories, state, priority, scope, created,
         ready, reason, destination, cancel, requirements, criteria, text, kind,
         reviews, acceptance, review_level, round_) = rows[0]  # fmt: skip
        unverified: tuple[str, ...] = ()
        if kind == "work":
            unverified = tuple(
                str(d)
                for (d,) in self._db.query(
                    "SELECT d.depends_on FROM dependencies d"  # noqa: S608
                    " JOIN tasks t ON t.task_id = d.depends_on"
                    " JOIN goals g ON g.goal_id = t.goal_id"
                    " WHERE d.task_id = ? AND " + LEVEL + " <> 'none'"
                    " AND t.acceptance <> 'accepted' AND (t.state = 'draft_ready'"
                    "  OR (t.state IN ('pending', 'running')"
                    "  AND EXISTS (SELECT 1 FROM revisions r WHERE r.task_id = t.task_id)))"
                    " ORDER BY d.depends_on",
                    (task_id,),
                )
            )
        waiting = self._db.query(
            "SELECT r.wait_reason FROM verifications v JOIN tasks r ON r.task_id = v.review_task"
            " WHERE v.task_id = ? AND v.invalidated_at IS NULL"
            " ORDER BY v.created_at DESC LIMIT 1",
            (task_id,),
        )
        reviewer_waiting = waiting[0][0] if waiting else None
        owner_version, decision, verified = self._current_version(task_id)
        dependencies = tuple(
            (str(d), _state(s))
            for d, s in self._db.query(
                "SELECT d.depends_on, t.state FROM dependencies d"
                " JOIN tasks t ON t.task_id = d.depends_on WHERE d.task_id = ?"
                " ORDER BY d.depends_on",
                (task_id,),
            )
        )
        inputs = tuple(
            self._input(str(source))
            for (source,) in self._db.query(
                "SELECT depends_on FROM task_inputs WHERE task_id = ? ORDER BY position",
                (task_id,),
            )
        )
        try:
            return TaskFacts(
                task_id=task_id,
                goal_id=str(goal_id),
                role=str(role),
                label=label_from(level, domains, categories),
                state=_state(state),
                priority=int(str(priority)),
                scope=frozenset(s for s in str(scope).split(",") if s),
                created_at=parse_time(created),
                ready_since=None if ready is None else parse_time(ready),
                wait_reason=None if reason is None else WaitReason(str(reason)),
                wait_destination=None if destination is None else str(destination),
                cancel_requested=cancel is not None,
                own_content_intact=all(
                    self._content.intact(str(d)) for d in (requirements, criteria, text)
                ),
                dependencies=dependencies,
                inputs=inputs,
                kind="review" if kind == "review" else "work",
                reviews_execution=None if reviews is None else str(reviews),
                unverified=unverified,
                acceptance=str(acceptance),
                level=ReviewLevel(str(review_level)),
                revision_round=int(str(round_)),
                reviewer_waiting=None
                if reviewer_waiting is None
                else WaitReason(str(reviewer_waiting)),
                owner_version=owner_version,
                owner_decision=decision,
                verified=verified,
            )
        except ValueError:
            raise StateError("a stored task is invalid") from None

    def _current_version(
        self, task_id: str
    ) -> tuple[bool, Literal["approved", "overridden", "rejected"] | None, bool]:
        """Who wrote the current version, the owner's decision on it and whether an
        independent review of it passed. Decisions are read without timestamps: an approval
        outranks an earlier rejection of the same version."""
        rows = self._db.query(
            "SELECT e.execution_id, e.origin FROM executions e"
            " JOIN artifacts a ON a.execution_id = e.execution_id"
            " WHERE e.task_id = ? AND e.status = 'success' ORDER BY e.attempt DESC LIMIT 1",
            (task_id,),
        )
        if not rows:
            return False, None, False
        execution, origin = rows[0]
        decisions = {
            (str(state), override is not None)
            for state, override in self._db.query(
                "SELECT state, override_reason FROM review_requests"
                " WHERE execution_id = ? AND state IN ('approved', 'rejected')",
                (str(execution),),
            )
        }
        decision: Literal["approved", "overridden", "rejected"] | None = None
        if ("approved", True) in decisions:
            decision = "overridden"
        elif ("approved", False) in decisions:
            decision = "approved"
        elif decisions:
            decision = "rejected"
        verified = bool(
            self._db.query(
                "SELECT 1 FROM verifications WHERE execution_id = ? AND verdict = 'pass'"
                " AND checks <> 'failed' AND invalidated_at IS NULL"
                " AND level IN ('independent', 'independent_and_owner')",
                (str(execution),),
            )
        )
        return origin == "owner", decision, verified

    def _draft(self, source: str) -> tuple[object, ...] | None:
        rows = self._db.query(
            "SELECT a.digest, a.classification, a.domains, a.categories, a.execution_id"
            " FROM artifacts a"
            " JOIN executions e ON e.execution_id = a.execution_id"
            " WHERE e.task_id = ? AND e.status = 'success' ORDER BY e.attempt DESC LIMIT 1",
            (source,),
        )
        return rows[0] if rows else None

    def _input(self, source: str) -> InputDraft:
        draft = self._draft(source)
        if draft is None:
            return InputDraft(task_id=source, digest=None, label=None, intact=False)
        digest, level, domains, categories, execution = draft
        return InputDraft(
            task_id=source,
            digest=str(digest),
            label=label_from(level, domains, categories),
            intact=self._content.intact(str(digest)),
            execution_id=str(execution),
        )

    def input_content(self, task_id: str) -> tuple[ContentItem, ...]:
        """The declared input drafts, verified, with their stored labels, in plan order."""
        items = []
        for draft in self.facts(task_id).inputs:
            if draft.digest is None or draft.label is None:
                raise StateError("an input draft does not exist")
            items.append(ContentItem(label=draft.label, content=self._content.read(draft.digest)))
        return tuple(items)

    def last_destination(self, task_id: str) -> str | None:
        rows = self._db.query(
            "SELECT destination_id FROM executions WHERE task_id = ? AND decision_id IS NOT NULL"
            " ORDER BY attempt DESC LIMIT 1",
            (task_id,),
        )
        return str(rows[0][0]) if rows else None

    # -- waiting and routing --------------------------------------------------------------

    def set_waiting(self, task_id: str, reason: WaitReason | None, destination: str | None) -> None:
        if (reason in NAMES_DESTINATION) != (destination is not None):
            raise StateError("a waiting destination belongs to the reasons that name one")
        with self._db.transaction():
            self._db.execute(
                "UPDATE tasks SET wait_reason = ?, wait_destination = ?"
                " WHERE task_id = ? AND state = 'pending'",
                (None if reason is None else reason.value, destination, task_id),
            )

    def mark_ready(self, task_id: str) -> None:
        """Record when the task first became eligible. Later calls keep the first time."""
        with self._db.transaction():
            self._db.execute(
                "UPDATE tasks SET ready_since = ?"
                " WHERE task_id = ? AND state = 'pending' AND ready_since IS NULL",
                (timestamp(self._clock), task_id),
            )

    def record_route(self, task_id: str, destination: str | None, reason: str) -> None:
        """Append a routing decision unless it repeats the last one for this task."""
        with self._db.transaction():
            last = self._db.query(
                "SELECT sequence, destination_id, reason FROM route_decisions"
                " WHERE task_id = ? ORDER BY sequence DESC LIMIT 1",
                (task_id,),
            )
            if last and (last[0][1], last[0][2]) == (destination, reason):
                return
            sequence = int(str(last[0][0])) + 1 if last else 0
            self._db.execute(
                "INSERT INTO route_decisions (task_id, sequence, decided_at, destination_id,"
                " reason) VALUES (?, ?, ?, ?, ?)",
                (task_id, sequence, timestamp(self._clock), destination, reason),
            )

    # -- destinations ---------------------------------------------------------------------

    def destination_states(self) -> dict[str, DestinationState]:
        found = {}
        for destination, state, until, reason in self._db.query(
            "SELECT destination_id, state, until, reason FROM destination_states"
        ):
            found[str(destination)] = DestinationState(
                destination_id=str(destination),
                state="cooling" if state == "cooling" else "paused",
                until=None if until is None else parse_time(until),
                reason=str(reason),
            )
        return found

    def cool(self, destination_id: str, until: datetime, reason: str) -> None:
        self._set_destination(destination_id, "cooling", until.isoformat(), reason)

    def pause(self, destination_id: str, reason: str) -> None:
        self._set_destination(destination_id, "paused", None, reason)

    def _set_destination(
        self, destination_id: str, state: str, until: str | None, reason: str
    ) -> None:
        """Record a pause without weakening one already there.

        A pause that needs the owner is never replaced, by a cooldown or by a second pause.
        Overlapping cooldowns keep the later end. Results from attempts that ran side by side
        can therefore arrive in any order.
        """
        with self._db.transaction():
            existing = self._db.query(
                "SELECT state, until FROM destination_states WHERE destination_id = ?",
                (destination_id,),
            )
            if existing:
                held_state, held_until = existing[0]
                if held_state == "paused":
                    return
                if (
                    state == "cooling"
                    and until is not None
                    and held_until is not None
                    and parse_time(held_until) >= parse_time(until)
                ):
                    return
            self._db.execute(
                "INSERT INTO destination_states (destination_id, state, until, reason, changed_at)"
                " VALUES (?, ?, ?, ?, ?) ON CONFLICT (destination_id) DO UPDATE SET"
                " state = excluded.state, until = excluded.until, reason = excluded.reason,"
                " changed_at = excluded.changed_at",
                (destination_id, state, until, reason, timestamp(self._clock)),
            )

    def clear_destination(self, destination_id: str, cleared_by: str = "owner") -> None:
        """Remove the active pause and keep a record of who cleared it, when, and what it was."""
        with self._db.transaction():
            rows = self._db.query(
                "SELECT state, reason, changed_at FROM destination_states WHERE destination_id = ?",
                (destination_id,),
            )
            if not rows:
                return
            state, reason, paused_at = rows[0]
            last = self._db.query(
                "SELECT max(sequence) FROM destination_clearances WHERE destination_id = ?",
                (destination_id,),
            )[0][0]
            self._db.execute(
                "INSERT INTO destination_clearances (destination_id, sequence, cleared_at,"
                " cleared_by, paused_state, paused_reason, paused_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    destination_id,
                    0 if last is None else int(str(last)) + 1,
                    timestamp(self._clock),
                    cleared_by,
                    state,
                    reason,
                    paused_at,
                ),
            )
            self._db.execute(
                "DELETE FROM destination_states WHERE destination_id = ?", (destination_id,)
            )

    def expire_cooldowns(self) -> None:
        now = self._clock()
        expired = [
            d.destination_id
            for d in self.destination_states().values()
            if d.state == "cooling" and d.until is not None and d.until <= now
        ]
        with self._db.transaction():
            for destination in expired:
                self._db.execute(
                    "DELETE FROM destination_states WHERE destination_id = ? AND state = 'cooling'",
                    (destination,),
                )

    # -- cancellation and owner decisions -------------------------------------------------

    def request_cancel(self, task_id: str) -> CancelOutcome:
        with self._db.transaction():
            state = self._state_of(task_id)
            cancelled: list[str] = []
            cancelling: list[str] = []
            first = "cancel_requested" not in self._events(task_id)
            if state in _UNFINISHED or (state == "draft_ready" and first):
                self._event(task_id, "cancel_requested")
                self._db.execute(
                    "UPDATE tasks SET cancel_requested_at = coalesce(cancel_requested_at, ?)"
                    " WHERE task_id = ?",
                    (timestamp(self._clock), task_id),
                )
            if state == "draft_ready" and first:
                self._event(task_id, "cancel_after_completion")
            elif state in _UNFINISHED:
                self._cancel_one(task_id, state, cancelled, cancelling)
            self._cascade(task_id, cancelled, cancelling)
            supersede_requests(self._db, task_id, timestamp(self._clock))
            return CancelOutcome(tuple(cancelled), tuple(cancelling))

    def cancel_goal(self, goal_id: str) -> CancelOutcome:
        with self._db.transaction():
            rows = self._db.query(
                "SELECT task_id FROM tasks WHERE goal_id = ? ORDER BY created_at, task_id",
                (goal_id,),
            )
            if not self._db.query("SELECT 1 FROM goals WHERE goal_id = ?", (goal_id,)):
                raise StateError("the goal does not exist")
            cancelled: list[str] = []
            cancelling: list[str] = []
            for (task,) in rows:
                task_id = str(task)
                state = self._state_of(task_id)
                if state not in _UNFINISHED or task_id in cancelled or task_id in cancelling:
                    continue
                self._event(task_id, "cancel_requested")
                self._db.execute(
                    "UPDATE tasks SET cancel_requested_at = coalesce(cancel_requested_at, ?)"
                    " WHERE task_id = ?",
                    (timestamp(self._clock), task_id),
                )
                self._cancel_one(task_id, state, cancelled, cancelling)
            # Finished drafts still on their way to acceptance: record the request so that no
            # review or revision starts for them after the owner said stop.
            for (task,) in self._db.query(
                "SELECT task_id FROM tasks WHERE goal_id = ? AND kind = 'work'"
                " AND state = 'draft_ready' AND cancel_requested_at IS NULL"
                " AND acceptance IN ('drafting', 'checking', 'under_review')"
                " ORDER BY created_at, task_id",
                (goal_id,),
            ):
                self._event(str(task), "cancel_requested")
                self._event(str(task), "cancel_after_completion")
                self._db.execute(
                    "UPDATE tasks SET cancel_requested_at = ? WHERE task_id = ?",
                    (timestamp(self._clock), str(task)),
                )
            for (task,) in rows:
                supersede_requests(self._db, str(task), timestamp(self._clock))
            return CancelOutcome(tuple(cancelled), tuple(cancelling))

    def settle_cancelled(self, task_id: str) -> None:
        """After a cancelled dispatch returns: an interrupted attempt settles the task as
        cancelled; an outcome that committed first is kept and the late request recorded."""
        with self._db.transaction():
            rows = self._db.query(
                "SELECT state, cancel_requested_at FROM tasks WHERE task_id = ?", (task_id,)
            )
            if not rows:
                raise StateError("the task does not exist")
            state, requested = rows[0]
            if requested is None:
                return
            if state == "interrupted":
                self._end(task_id, "cancelled")
            elif state in ("draft_ready", "failed") and "cancel_after_completion" not in (
                self._events(task_id)
            ):
                self._event(task_id, "cancel_after_completion")

    def retry(self, task_id: str, *, finished_review: bool = False) -> None:
        """Return a failed or interrupted task to ``pending`` with one more attempt.
        ``finished_review`` also allows a review task whose reply could not be used."""
        allowed = (
            ("failed", "interrupted", "draft_ready")
            if finished_review
            else (
                "failed",
                "interrupted",
            )
        )
        with self._db.transaction():
            if self._state_of(task_id) not in allowed:
                raise ConflictError("only a failed or interrupted task can be retried")
            budget = self._db.query(
                "SELECT attempt_budget FROM tasks WHERE task_id = ?", (task_id,)
            )[0][0]
            if int(str(budget)) >= 10:
                raise ConflictError("the task has used its largest attempt budget")
            self._db.execute(
                "UPDATE tasks SET state = 'pending', attempt_budget = attempt_budget + 1,"
                " ended_at = NULL, ready_since = NULL, cancel_requested_at = NULL,"
                " wait_reason = NULL, wait_destination = NULL WHERE task_id = ?",
                (task_id,),
            )
            self._event(task_id, "retried")

    def abandon(self, task_id: str) -> CancelOutcome:
        with self._db.transaction():
            state = self._state_of(task_id)
            if state not in ("failed", "interrupted") and not self._db.query(
                "SELECT 1 FROM tasks WHERE task_id = ? AND kind = 'work'"
                " AND state = 'draft_ready' AND acceptance IN"
                " ('review_failed', 'review_inconclusive', 'review_incomplete')",
                (task_id,),
            ):
                raise ConflictError(
                    "only a failed or interrupted task, or a draft waiting for the owner's"
                    " decision, can be abandoned"
                )
            self._end(task_id, "abandoned")
            self._event(task_id, "abandoned")
            supersede_requests(self._db, task_id, timestamp(self._clock))
            cancelled: list[str] = []
            cancelling: list[str] = []
            self._cascade(task_id, cancelled, cancelling)
            return CancelOutcome(tuple(cancelled), tuple(cancelling))

    # -- helpers --------------------------------------------------------------------------

    def _state_of(self, task_id: str) -> str:
        rows = self._db.query("SELECT state FROM tasks WHERE task_id = ?", (task_id,))
        if not rows:
            raise StateError("the task does not exist")
        return str(rows[0][0])

    def _end(self, task_id: str, state: str) -> None:
        self._db.execute(
            "UPDATE tasks SET state = ?, ended_at = coalesce(ended_at, ?), ready_since = NULL,"
            " wait_reason = NULL, wait_destination = NULL WHERE task_id = ?",
            (state, timestamp(self._clock), task_id),
        )

    def _cancel_one(
        self, task_id: str, state: str, cancelled: list[str], cancelling: list[str]
    ) -> None:
        if state == "running":
            cancelling.append(task_id)
        else:
            self._end(task_id, "cancelled")
            cancelled.append(task_id)

    def _cascade(self, task_id: str, cancelled: list[str], cancelling: list[str]) -> None:
        """Cancel every unfinished task that depends on ``task_id``, directly or not."""
        rows = self._db.query(
            "WITH RECURSIVE dependents(id) AS ("
            " SELECT task_id FROM dependencies WHERE depends_on = ?"
            " UNION SELECT d.task_id FROM dependencies d JOIN dependents ON d.depends_on = id)"
            " SELECT t.task_id, t.state FROM tasks t JOIN dependents ON t.task_id = id"
            " ORDER BY t.created_at, t.task_id",
            (task_id,),
        )
        for dependent, state in rows:
            dependent_id = str(dependent)
            if str(state) not in _UNFINISHED or dependent_id in cancelled + cancelling:
                continue
            self._event(dependent_id, "cancelled_by_dependency")
            self._db.execute(
                "UPDATE tasks SET cancel_requested_at = coalesce(cancel_requested_at, ?)"
                " WHERE task_id = ?",
                (timestamp(self._clock), dependent_id),
            )
            self._cancel_one(dependent_id, str(state), cancelled, cancelling)

    def _events(self, task_id: str) -> list[str]:
        return [
            str(r[0])
            for r in self._db.query(
                "SELECT kind FROM task_events WHERE task_id = ? ORDER BY sequence", (task_id,)
            )
        ]

    def _event(self, task_id: str, kind: str) -> None:
        last = self._db.query(
            "SELECT max(sequence) FROM task_events WHERE task_id = ?", (task_id,)
        )[0][0]
        self._db.execute(
            "INSERT INTO task_events (task_id, sequence, at, kind) VALUES (?, ?, ?, ?)",
            (task_id, 0 if last is None else int(str(last)) + 1, timestamp(self._clock), kind),
        )


def _state(value: object) -> TaskState:
    try:
        return TaskState(str(value))
    except ValueError:
        raise StateError("a stored task state is invalid") from None
