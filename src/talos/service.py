"""The Telegram-independent application service (design: Application service).

Every interface (Telegram, the local control socket, a future dashboard) calls this service
and renders its typed results itself. Database effects join the caller's transaction;
anything that must not happen unless that transaction commits (waking the scheduler,
stopping workers) is queued and run by ``run_after_commit``.
"""

import re
from collections.abc import Callable, Mapping
from datetime import datetime, timedelta
from typing import Literal, Protocol

from talos.atlas.intake import parse_submission, submission_plan
from talos.config import SubmissionConfig
from talos.errors import ConflictError, SubmissionError
from talos.forge.capacity import CapacityLimiter
from talos.gate.requests import OVERRIDDEN
from talos.memory.approvals import ApprovalStore
from talos.memory.messaging import MessagingStore, PausedBy
from talos.memory.plans import PlanStore
from talos.memory.records import new_identifier, parse_time
from talos.memory.recovery import Memory
from talos.memory.scheduling import SchedulingStore
from talos.models import DestinationKind, StrictModel
from talos.nexus.quota import QuotaReport
from talos.nexus.status import task_status
from talos.sentinel.authorizer import Clock
from talos.sentinel.registry import PolicyRegistry

_PREFIX = re.compile(r"^[0-9a-f]{8,32}$")
_ACTIVE = ("pending", "running")
_ENDED = ("failed", "cancelled", "abandoned", "interrupted")
_WAITING = "('awaiting_owner', 'review_failed', 'review_inconclusive', 'review_incomplete')"


class SchedulerControl(Protocol):
    def wake_owner(self) -> None: ...

    def stop_workers(self, task_ids: tuple[str, ...]) -> None: ...


class Submitted(StrictModel):
    goal_id: str
    task_id: str
    classification: str
    level: str


class TaskEntry(StrictModel):
    task_id: str
    goal_id: str
    kind: str
    status: str


class TaskList(StrictModel):
    entries: tuple[TaskEntry, ...]
    more: int


class Overview(StrictModel):
    paused: bool
    running: int
    pending: int
    waiting_for_owner: int
    accepted: int
    ended: int


class WorkerEntry(StrictModel):
    destination_id: str
    kind: str
    vendor: str
    held: bool
    in_use: int
    task_ids: tuple[str, ...]


class LimitEntry(StrictModel):
    destination_id: str
    report: QuotaReport | None
    age: timedelta | None


class ApprovalEntry(StrictModel):
    task_id: str
    goal_id: str
    kind: Literal["draft", "disclosure"]
    status: str
    request_id: str | None
    expires_at: datetime | None
    remote: bool
    """Telegram may decide it: a draft whose presentation completed locally (D-065)."""


class CancelResult(StrictModel):
    task_id: str
    cancelled: bool
    cancelling: bool


class ApplicationService:
    def __init__(
        self,
        memory: Memory,
        clock: Clock,
        owner_id: str,
        registry: PolicyRegistry,
        *,
        submission: SubmissionConfig | None,
        control: SchedulerControl | None = None,
        capacity: CapacityLimiter | None = None,
        quotas: Callable[[], Mapping[str, QuotaReport]] = dict,
    ) -> None:
        self._memory = memory
        self._db = memory.database
        self._clock = clock
        self._owner = owner_id
        self._registry = registry
        self._submission = submission
        self._control = control
        self._capacity = capacity
        self._quotas = quotas
        self._approvals = ApprovalStore(memory.database, memory.content, clock)
        self._scheduling = SchedulingStore(memory.database, memory.content, clock)
        self._messaging = MessagingStore(memory.database, clock)
        self._plans = PlanStore(memory.database, memory.records)
        self._after: list[Callable[[], None]] = []

    # -- after the caller's commit --------------------------------------------------------

    def run_after_commit(self) -> None:
        """Run what the committed effects queued. Call it only after the commit."""
        queued, self._after = self._after, []
        for action in queued:
            action()

    def discard_after_commit(self) -> None:
        """The caller's transaction rolled back: forget what it queued."""
        self._after = []

    def _wake(self) -> None:
        if self._control is not None:
            self._after.append(self._control.wake_owner)

    # -- submitting -----------------------------------------------------------------------

    def submit(self, text: str) -> Submitted:
        if self._submission is None:
            raise SubmissionError("set [telegram.submission] in the configuration first")
        submission = parse_submission(text, self._submission)
        plan = submission_plan(submission, self._submission, self._owner, new_identifier())
        ids = self._plans.store(plan, self._registry)
        self._wake()
        return Submitted(
            goal_id=plan.goal.goal_id,
            task_id=ids["draft"],
            classification=submission.classification.value,
            level=self._submission.review_level,
        )

    # -- reading --------------------------------------------------------------------------

    def overview(self) -> Overview:
        counts = {
            str(state): int(str(count))
            for state, count in self._db.query(
                "SELECT CASE WHEN t.state = 'draft_ready' AND t.acceptance IN "  # noqa: S608
                + _WAITING
                + " THEN 'owner' WHEN t.state = 'draft_ready' THEN 'accepted' ELSE t.state END,"
                " count(*) FROM tasks t JOIN goals g USING (goal_id) WHERE g.owner_id = ?"
                " GROUP BY 1",
                (self._owner,),
            )
        }
        return Overview(
            paused=self._messaging.paused(),
            running=counts.get("running", 0),
            pending=counts.get("pending", 0),
            waiting_for_owner=counts.get("owner", 0),
            accepted=counts.get("accepted", 0),
            ended=sum(counts.get(state, 0) for state in _ENDED),
        )

    def tasks(self, limit: int = 10) -> TaskList:
        """Active tasks and drafts waiting for the owner, newest first."""
        return self._list(
            "(t.state IN ('pending', 'running') OR (t.state = 'draft_ready' AND t.acceptance IN "
            + _WAITING
            + "))",
            "t.created_at DESC, t.rowid DESC",
            limit,
        )

    def history(self, limit: int = 10) -> TaskList:
        """Recently ended tasks, newest first: accepted drafts and stopped tasks."""
        return self._list(
            "((t.state = 'draft_ready' AND t.acceptance NOT IN " + _WAITING + ") OR t.state IN"
            " ('failed', 'cancelled', 'abandoned', 'interrupted'))",
            "coalesce(t.ended_at, t.created_at) DESC, t.rowid DESC",
            limit,
        )

    def _list(self, where: str, order: str, limit: int) -> TaskList:
        rows = self._db.query(
            "SELECT t.task_id, t.goal_id, t.kind FROM tasks t JOIN goals g USING (goal_id)"  # noqa: S608
            " WHERE g.owner_id = ? AND " + where + " ORDER BY " + order,
            (self._owner,),
        )
        entries = tuple(
            TaskEntry(
                task_id=str(task),
                goal_id=str(goal),
                kind=str(kind),
                status=self._status(str(task)),
            )
            for task, goal, kind in rows[:limit]
        )
        return TaskList(entries=entries, more=max(0, len(rows) - limit))

    def _status(self, task_id: str) -> str:
        held = self._capacity.is_held if self._capacity else (lambda destination: False)
        return task_status(
            self._scheduling.facts(task_id), held, self._scheduling.last_destination(task_id)
        )

    def workers(self) -> tuple[WorkerEntry, ...]:
        running: dict[str, list[str]] = {}
        for task, destination in self._db.query(
            "SELECT e.task_id, e.destination_id FROM executions e"
            " JOIN tasks t ON t.task_id = e.task_id WHERE t.state = 'running'"
            " AND e.state = 'running' ORDER BY e.started_at"
        ):
            running.setdefault(str(destination), []).append(str(task))
        return tuple(
            WorkerEntry(
                destination_id=d.destination_id,
                kind=d.kind.value,
                vendor=d.vendor,
                held=bool(self._capacity and self._capacity.is_held(d.destination_id)),
                in_use=self._capacity.in_use(d.destination_id) if self._capacity else 0,
                task_ids=tuple(running.get(d.destination_id, ())),
            )
            for d in self._registry.destinations
            if d.kind is not DestinationKind.TELEGRAM
        )

    def limits(self) -> tuple[LimitEntry, ...]:
        """A trusted report where one exists; otherwise unknown. Never an estimate."""
        reports = self._quotas()
        now = self._clock()
        entries: list[LimitEntry] = []
        for destination in self._registry.destinations:
            if destination.kind is DestinationKind.TELEGRAM:
                continue
            report = reports.get(destination.destination_id)
            entries.append(
                LimitEntry(
                    destination_id=destination.destination_id,
                    report=report,
                    age=None if report is None else max(timedelta(0), now - report.observed),
                )
            )
        return tuple(entries)

    def approvals(self) -> tuple[ApprovalEntry, ...]:
        rows = self._db.query(
            "SELECT t.task_id, t.goal_id, CASE WHEN t.state = 'draft_ready' THEN 'draft'"  # noqa: S608
            " ELSE 'disclosure' END, t.acceptance FROM tasks t JOIN goals g USING (goal_id)"
            " WHERE g.owner_id = ? AND ((t.kind = 'work' AND t.state = 'draft_ready'"
            "  AND t.acceptance IN " + _WAITING + ")"
            "  OR (t.state = 'pending' AND t.wait_reason = 'awaiting_approval'))"
            " ORDER BY t.created_at, t.task_id",
            (self._owner,),
        )
        now = self._clock()
        entries: list[ApprovalEntry] = []
        for task, goal, kind, acceptance in rows:
            table = "review_requests" if kind == "draft" else "disclosure_requests"
            column = "presented_locally_at" if kind == "draft" else "NULL"
            open_ = self._db.query(
                f"SELECT request_id, expires_at, {column} FROM {table}"  # noqa: S608
                " WHERE task_id = ? AND state = 'open'",
                (str(task),),
            )
            request_id: str | None = None
            expires: datetime | None = None
            remote = False
            if open_ and parse_time(str(open_[0][1])) > now:
                request_id, expires = str(open_[0][0]), parse_time(str(open_[0][1]))
                remote = open_[0][2] is not None and acceptance not in OVERRIDDEN
            entries.append(
                ApprovalEntry(
                    task_id=str(task),
                    goal_id=str(goal),
                    kind="draft" if kind == "draft" else "disclosure",
                    status=self._status(str(task)),
                    request_id=request_id,
                    expires_at=expires,
                    remote=remote,
                )
            )
        return tuple(entries)

    # -- acting ---------------------------------------------------------------------------

    def resolve_task(self, reference: str) -> str:
        """A task of the owner named by its id or a unique prefix of at least 8 characters."""
        prefix = reference.strip().lower()
        if not _PREFIX.fullmatch(prefix):
            raise ConflictError("name a task by at least 8 characters of its id")
        rows = self._db.query(
            "SELECT t.task_id FROM tasks t JOIN goals g USING (goal_id)"
            " WHERE g.owner_id = ? AND substr(t.task_id, 1, ?) = ? LIMIT 2",
            (self._owner, len(prefix), prefix),
        )
        if len(rows) != 1:
            raise ConflictError("no single task has that id")
        return str(rows[0][0])

    def cancel(self, reference: str) -> CancelResult:
        task_id = self.resolve_task(reference)
        outcome = self._scheduling.request_cancel(task_id)
        stopped = outcome.cancelled + outcome.cancelling
        if not stopped:
            raise ConflictError("the task cannot be cancelled now")
        if self._control is not None:
            control = self._control
            self._after.append(lambda: control.stop_workers(stopped))
        return CancelResult(
            task_id=task_id,
            cancelled=task_id in outcome.cancelled,
            cancelling=task_id in outcome.cancelling,
        )

    def pause(self, by: PausedBy) -> bool:
        return self._messaging.set_paused(by)

    def resume(self) -> bool:
        paused = self._messaging.set_paused(None)
        self._wake()
        return paused

    def approve_presented(self, request_id: str, code: str) -> str:
        """Approve a draft whose exact version was presented locally in full (D-065). An
        override is never possible here: those decisions stay local."""
        task_id = self._remote_decidable(request_id)
        self._approvals.approve(request_id, code, self._owner)
        self._wake()
        return self._status(task_id)

    def reject_presented(self, request_id: str, code: str) -> None:
        self._remote_decidable(request_id)
        self._approvals.reject(request_id, code, self._owner)

    def _remote_decidable(self, request_id: str) -> str:
        rows = self._db.query(
            "SELECT r.task_id, r.presented_locally_at, t.acceptance FROM review_requests r"
            " JOIN tasks t ON t.task_id = r.task_id JOIN goals g ON g.goal_id = t.goal_id"
            " WHERE r.request_id = ? AND g.owner_id = ?",
            (request_id, self._owner),
        )
        if not rows:
            raise ConflictError("there is no such review request")
        task_id, presented, acceptance = rows[0]
        if acceptance in OVERRIDDEN:
            raise ConflictError("this decision needs an override: decide it locally")
        if presented is None:
            raise ConflictError("show the draft locally first: it was not presented locally")
        return str(task_id)
