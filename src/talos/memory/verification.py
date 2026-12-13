"""Verification state in the database: lineage, verifications, review tasks, replies and
revisions (D-045 to D-050).

Rows hold ids, closed values, digests, counts and times only. Corrections and criteria live in
content files.
"""

from typing import Literal

from talos.council.decisions import Next
from talos.council.levels import ReviewLevel
from talos.council.verdict import REVIEW_INSTRUCTION, Outcome, Verdict
from talos.errors import ConflictError, StateError
from talos.memory.approvals import supersede_requests
from talos.memory.content import ContentStore
from talos.memory.database import Database
from talos.memory.records import (
    TaskState,
    label_columns,
    label_from,
    new_identifier,
    timestamp,
)
from talos.models import ContentLabel, StrictModel, derive_label
from talos.sentinel.authorizer import Clock

LEVEL = (
    "CASE WHEN t.consequential = 1 THEN 'independent_and_owner'"
    " ELSE coalesce(t.review_level, g.review_default, 'none') END"
)
"""A task's effective review level in SQL, for tasks ``t`` joined to goals ``g`` (D-043)."""

ReplyOutcome = Literal["valid", "malformed", "stale", "contributor"]


class Draft(StrictModel):
    """A writer's latest draft that has no verification yet."""

    task_id: str
    execution_id: str
    digest: str
    level: ReviewLevel
    round: int
    budget: int
    checks_digest: str | None
    criteria_count: int
    criteria_digest: str
    origin: Literal["provider", "owner"] = "provider"
    """``owner`` for a version the owner imported (D-052)."""


class SourceItem(StrictModel):
    """A stored draft or correction a request carries, with its label and where it came from."""

    kind: Literal["input", "previous_draft", "corrections", "reviewed_draft"]
    reference: str
    digest: str
    label: ContentLabel


class EndedReview(StrictModel):
    """A review task that ended while its writer was under review."""

    review_task: str
    verification_id: str
    writer_task: str
    writer_execution: str
    state: TaskState
    execution_id: str | None
    """The review task's latest attempt, if it made one."""
    vendor: str | None
    has_reply: bool
    """Whether that attempt produced a reply."""
    level: ReviewLevel
    round: int
    budget: int
    criteria_count: int
    """The writer's level, revision round, attempt budget and number of criteria."""
    owner_version: bool = False
    """The reviewed version was imported by the owner (D-052)."""


class VerificationStore:
    def __init__(self, database: Database, content: ContentStore, clock: Clock) -> None:
        self._db = database
        self._content = content
        self._clock = clock

    @property
    def content(self) -> ContentStore:
        return self._content

    # -- lineage --------------------------------------------------------------------------

    def contributors(self, execution_id: str) -> frozenset[str] | None:
        """Every vendor that contributed to this draft: its own attempt's vendor and, through
        recorded sources, every upstream draft, earlier version and correction. ``None`` when
        any part of the lineage is unknown, which fails closed (D-045)."""
        found: set[str] = set()
        seen: set[str] = set()
        pending = [execution_id]
        while pending:
            current = pending.pop()
            if current in seen:
                continue
            seen.add(current)
            rows = self._db.query(
                "SELECT vendor FROM executions WHERE execution_id = ?", (current,)
            )
            if not rows or rows[0][0] is None:
                return None
            found.add(str(rows[0][0]))
            for kind, source_execution, source_verification in self._db.query(
                "SELECT kind, source_execution, source_verification FROM attempt_sources"
                " WHERE execution_id = ? ORDER BY position",
                (current,),
            ):
                if kind == "corrections":
                    vendor = self._db.query(
                        "SELECT reviewer_vendor FROM verifications WHERE verification_id = ?",
                        (source_verification,),
                    )
                    if not vendor or vendor[0][0] is None:
                        return None
                    found.add(str(vendor[0][0]))
                elif kind in ("input", "previous_draft"):
                    pending.append(str(source_execution))
                elif kind != "reviewed_draft":
                    raise StateError("a stored attempt source is invalid")
        return frozenset(found)

    # -- drafts and checks ----------------------------------------------------------------

    def drafts_to_verify(self) -> tuple[Draft, ...]:
        """Work tasks whose latest draft has no verification yet and whose acceptance has not
        been decided another way (a damaged draft waits for the owner)."""
        rows = self._db.query(
            "SELECT t.task_id, e.execution_id, a.digest, " + LEVEL + ", t.revision_round,"  # noqa: S608
            " t.attempt_budget, t.checks_digest, coalesce(t.criteria_count, 0),"
            " t.criteria_digest, e.origin"
            " FROM tasks t JOIN goals g ON g.goal_id = t.goal_id"
            " JOIN executions e ON e.task_id = t.task_id AND e.attempt = ("
            "  SELECT max(attempt) FROM executions WHERE task_id = t.task_id"
            "  AND status = 'success')"
            " JOIN artifacts a ON a.execution_id = e.execution_id"
            " WHERE t.kind = 'work' AND t.state = 'draft_ready'"
            " AND t.acceptance IN ('drafting', 'checking')"
            " AND NOT EXISTS (SELECT 1 FROM verifications v WHERE v.execution_id = e.execution_id)"
            " ORDER BY t.created_at, t.task_id"
        )
        try:
            return tuple(
                Draft(
                    task_id=str(task),
                    execution_id=str(execution),
                    digest=str(digest),
                    level=ReviewLevel(str(level)),
                    round=int(str(round_)),
                    budget=int(str(budget)),
                    checks_digest=None if checks is None else str(checks),
                    criteria_count=int(str(count)),
                    criteria_digest=str(criteria),
                    origin="owner" if origin == "owner" else "provider",
                )
                for (
                    task,
                    execution,
                    digest,
                    level,
                    round_,
                    budget,
                    checks,
                    count,
                    criteria,
                    origin,
                ) in rows
            )
        except ValueError:
            raise StateError("a stored task is invalid") from None

    def accept(self, draft: Draft, checks: Literal["passed", "skipped"]) -> None:
        """Accept a draft that needs no review: level ``none`` or passing ``checks``."""
        with self._db.transaction():
            self._insert_verification(draft, checks, None)
            self._set_acceptance(draft.task_id, "accepted")

    def await_owner(self, draft: Draft, checks: Literal["passed", "skipped"]) -> None:
        """An owner version that needs no review, or passed its checks, waits for the owner's
        approval (D-052): an edit is never approved by being made."""
        with self._db.transaction():
            self._insert_verification(draft, checks, None)
            self._set_acceptance(draft.task_id, "awaiting_owner")

    def fail_checks(self, draft: Draft, then: Literal["revise", "review_failed"]) -> None:
        """Record failed checks and apply their result in one transaction (D-049)."""
        with self._db.transaction():
            verification_id = self._insert_verification(draft, "failed", None)
            if self._stopped(draft.task_id):
                self._set_acceptance(draft.task_id, "review_incomplete")
            elif then == "revise":
                self._start_revision(verification_id, "automatic")
            else:
                self._set_acceptance(draft.task_id, "review_failed")

    def damaged(self, task_id: str) -> None:
        """A draft that cannot be read is not evidence of anything: the owner decides."""
        with self._db.transaction():
            self._set_acceptance(task_id, "review_incomplete")

    def open_review(
        self, draft: Draft, checks: Literal["passed", "skipped"], label: ContentLabel
    ) -> str | None:
        """Record the checks and create the one review task for this exact version. A writer
        the owner cancelled gets no review: it waits for the owner instead (``None``)."""
        review_task = new_identifier()
        columns = label_columns(label)
        with self._db.transaction():
            if self._stopped(draft.task_id):
                self._set_acceptance(draft.task_id, "review_incomplete")
                return None
            goal = self._db.query("SELECT goal_id FROM tasks WHERE task_id = ?", (draft.task_id,))
            if not goal:
                raise StateError("the task does not exist")
            instruction = self._content.write(REVIEW_INSTRUCTION)
            self._db.execute(
                "INSERT INTO content (digest, size) VALUES (?, ?)"
                " ON CONFLICT (digest) DO UPDATE SET removed_at = NULL",
                (instruction, len(REVIEW_INSTRUCTION)),
            )
            self._db.execute(
                "INSERT INTO tasks (task_id, goal_id, role, classification, domains, categories,"
                " requirements_digest, criteria_digest, state, attempt_budget, created_at, kind,"
                " reviews_execution, criteria_count, acceptance)"
                " VALUES (?, ?, 'reviewer', ?, ?, ?, ?, ?, 'pending', 1, ?, 'review', ?, ?,"
                " 'not_applicable')",
                (
                    review_task,
                    str(goal[0][0]),
                    *columns,
                    instruction,
                    draft.criteria_digest,
                    timestamp(self._clock),
                    draft.execution_id,
                    draft.criteria_count,
                ),
            )
            self._db.execute(
                "INSERT INTO dependencies (task_id, depends_on) VALUES (?, ?)",
                (review_task, draft.task_id),
            )
            self._insert_verification(draft, checks, review_task)
            self._set_acceptance(draft.task_id, "under_review")
        return review_task

    def review_label(self, draft: Draft) -> ContentLabel:
        """The label of everything a review of this version carries: the writer's task text,
        the draft and the input drafts the writer was sent."""
        rows = self._db.query(
            "SELECT classification, domains, categories FROM tasks WHERE task_id = ?",
            (draft.task_id,),
        )
        rows += self._db.query(
            "SELECT a.classification, a.domains, a.categories FROM artifacts a"
            " WHERE a.execution_id = ? OR a.execution_id IN ("
            "  SELECT source_execution FROM attempt_sources"
            "  WHERE execution_id = ? AND kind = 'input')",
            (draft.execution_id, draft.execution_id),
        )
        if len(rows) < 2:
            raise StateError("the draft under review does not exist")
        return derive_label([label_from(*row) for row in rows])

    def review_sources(
        self, reviewed_execution: str
    ) -> tuple[str, ContentLabel, tuple[SourceItem, ...]]:
        """For a review of this version: the writer task, its label, then the draft under review
        and every input draft that version was sent, in order (D-050)."""
        writer = self._db.query(
            "SELECT t.task_id, t.classification, t.domains, t.categories FROM executions e"
            " JOIN tasks t ON t.task_id = e.task_id WHERE e.execution_id = ?",
            (reviewed_execution,),
        )
        if not writer:
            raise StateError("the draft under review does not exist")
        task_id, *columns = writer[0]
        items = [self._artifact_item("reviewed_draft", reviewed_execution)]
        for (source,) in self._db.query(
            "SELECT source_execution FROM attempt_sources WHERE execution_id = ?"
            " AND kind = 'input' ORDER BY position",
            (reviewed_execution,),
        ):
            items.append(self._artifact_item("input", str(source)))
        return str(task_id), label_from(*columns), tuple(items)

    def revision_items(self, task_id: str) -> tuple[SourceItem, ...]:
        """What a revision attempt adds: the previous draft and, after a failing review, the
        corrections, labelled as the review that wrote them. Empty for a task never revised."""
        sources = self.revision_sources(task_id)
        if sources is None:
            return ()
        previous, corrections, verification = sources
        items = [self._artifact_item("previous_draft", previous)]
        if corrections is not None:
            rows = self._db.query(
                "SELECT r.classification, r.domains, r.categories FROM verifications v"
                " JOIN tasks r ON r.task_id = v.review_task WHERE v.verification_id = ?",
                (verification,),
            )
            if not rows:
                raise StateError("the review behind these corrections does not exist")
            items.append(
                SourceItem(
                    kind="corrections",
                    reference=verification,
                    digest=corrections,
                    label=label_from(*rows[0]),
                )
            )
        return tuple(items)

    def _artifact_item(self, kind: str, execution_id: str) -> SourceItem:
        rows = self._db.query(
            "SELECT digest, classification, domains, categories FROM artifacts"
            " WHERE execution_id = ?",
            (execution_id,),
        )
        if not rows:
            raise StateError("a source draft does not exist")
        digest, *columns = rows[0]
        return SourceItem.model_validate(
            {
                "kind": kind,
                "reference": execution_id,
                "digest": str(digest),
                "label": label_from(*columns),
            }
        )

    # -- reviews --------------------------------------------------------------------------

    def reviews_to_settle(self) -> tuple[EndedReview, ...]:
        """Ended review tasks of writers still under review, whose latest attempt (if any)
        has not been handled yet."""
        rows = self._db.query(
            "SELECT r.task_id, v.verification_id, v.task_id, v.execution_id, r.state,"  # noqa: S608
            " e.execution_id, e.vendor, a.execution_id IS NOT NULL, " + LEVEL + ","
            " t.revision_round, t.attempt_budget, coalesce(t.criteria_count, 0),"
            " (SELECT origin FROM executions w WHERE w.execution_id = v.execution_id)"
            " FROM verifications v JOIN tasks r ON r.task_id = v.review_task"
            " JOIN tasks t ON t.task_id = v.task_id JOIN goals g ON g.goal_id = t.goal_id"
            " LEFT JOIN executions e ON e.task_id = r.task_id AND e.attempt = ("
            "  SELECT max(attempt) FROM executions WHERE task_id = r.task_id)"
            " LEFT JOIN artifacts a ON a.execution_id = e.execution_id"
            " WHERE v.verdict IS NULL AND t.acceptance = 'under_review'"
            " AND r.state IN ('draft_ready', 'failed', 'interrupted', 'cancelled', 'abandoned')"
            " AND (e.execution_id IS NULL OR NOT EXISTS ("
            "  SELECT 1 FROM review_replies p WHERE p.review_execution = e.execution_id))"
            " ORDER BY v.created_at, v.verification_id"
        )
        try:
            return tuple(
                EndedReview(
                    review_task=str(review),
                    verification_id=str(verification),
                    writer_task=str(writer),
                    writer_execution=str(writer_execution),
                    state=TaskState(str(state)),
                    execution_id=None if execution is None else str(execution),
                    vendor=None if vendor is None else str(vendor),
                    has_reply=bool(has_reply),
                    level=ReviewLevel(str(level)),
                    round=int(str(round_)),
                    budget=int(str(budget)),
                    criteria_count=int(str(count)),
                    owner_version=origin == "owner",
                )
                for (
                    review,
                    verification,
                    writer,
                    writer_execution,
                    state,
                    execution,
                    vendor,
                    has_reply,
                    level,
                    round_,
                    budget,
                    count,
                    origin,
                ) in rows
            )
        except ValueError:
            raise StateError("a stored task is invalid") from None

    def is_current(self, review: EndedReview) -> bool:
        """Whether the reviewed version is still the writer's current, valid draft."""
        rows = self._db.query(
            "SELECT v.invalidated_at IS NULL AND v.execution_id = ("
            " SELECT e.execution_id FROM executions e WHERE e.task_id = v.task_id"
            " AND e.status = 'success' ORDER BY e.attempt DESC LIMIT 1)"
            " FROM verifications v WHERE v.verification_id = ?",
            (review.verification_id,),
        )
        return bool(rows and rows[0][0])

    def reply_if_intact(self, review: EndedReview) -> bytes | None:
        """The reviewer's reply, or ``None`` if its content is damaged (treated as malformed)."""
        rows = self._db.query(
            "SELECT digest FROM artifacts WHERE execution_id = ?", (review.execution_id,)
        )
        if not rows:
            raise StateError("the review has no reply")
        digest = str(rows[0][0])
        return self._content.read(digest) if self._content.intact(digest) else None

    def settle_review(
        self,
        review: EndedReview,
        outcome: ReplyOutcome | None,
        verdict: Verdict | None,
        then: Next | None,
    ) -> None:
        """Record what the review produced and apply its result to the writer, all in one
        transaction (D-049). ``outcome=None`` is an attempt without a usable reply; ``then``
        is ``None`` for a stale reply, which changes no writer."""
        if (outcome == "valid") != (verdict is not None):
            raise StateError("a verdict belongs to a valid reply and to nothing else")
        with self._db.transaction():
            now = timestamp(self._clock)
            if review.execution_id is not None:
                self._db.execute(
                    "INSERT INTO review_replies (review_execution, verification_id, outcome,"
                    " decided_at) VALUES (?, ?, ?, ?)",
                    (review.execution_id, review.verification_id, outcome or "no_reply", now),
                )
            if verdict is not None:
                corrections = None
                if verdict.corrections:
                    corrections = self._content.write(verdict.corrections)
                    self._db.execute(
                        "INSERT INTO content (digest, size) VALUES (?, ?)"
                        " ON CONFLICT (digest) DO UPDATE SET removed_at = NULL",
                        (corrections, len(verdict.corrections)),
                    )
                changed = self._db.execute(
                    "UPDATE verifications SET verdict = ?, reviewer_execution = ?,"
                    " reviewer_vendor = ?, criteria_passed = ?, criteria_failed = ?,"
                    " criteria_unclear = ?, corrections_digest = ?, decided_at = ?"
                    " WHERE verification_id = ? AND verdict IS NULL",
                    (
                        _VERDICTS[verdict.outcome],
                        review.execution_id,
                        review.vendor,
                        verdict.passed,
                        verdict.failed,
                        verdict.unclear,
                        corrections,
                        now,
                        review.verification_id,
                    ),
                )
                if changed != 1:
                    raise ConflictError("the version already has a verdict")
            if then is None:
                return
            if then is Next.REVISE and self._stopped(review.writer_task):
                then = Next.REVIEW_INCOMPLETE
            if then is Next.REVISE:
                self._start_revision(review.verification_id, "automatic")
            else:
                self._set_acceptance(review.writer_task, _ACCEPTANCE[then])

    def reopen_reviews(self) -> None:
        """A writer waiting on an incomplete review is under review again once the owner has
        retried its review task."""
        with self._db.transaction():
            self._db.execute(
                "UPDATE tasks SET acceptance = 'under_review'"
                " WHERE acceptance = 'review_incomplete' AND EXISTS ("
                "  SELECT 1 FROM verifications v JOIN tasks r ON r.task_id = v.review_task"
                "  WHERE v.task_id = tasks.task_id AND v.invalidated_at IS NULL"
                "  AND v.verdict IS NULL AND r.state IN ('pending', 'running'))"
            )

    # -- revisions ------------------------------------------------------------------------

    def start_revision(
        self, verification_id: str, started_by: Literal["automatic", "owner"]
    ) -> None:
        with self._db.transaction():
            self._start_revision(verification_id, started_by)

    def owner_revision(self, task_id: str) -> None:
        """The owner sends a draft that failed review, got an inconclusive verdict, or that
        the owner rejected, back to its writer once more. Recorded as the owner's decision,
        never as automatic."""
        with self._db.transaction():
            rows = self._db.query(
                "SELECT v.verification_id FROM tasks t JOIN verifications v"
                " ON v.task_id = t.task_id AND v.invalidated_at IS NULL"
                " WHERE t.task_id = ? AND t.kind = 'work' AND t.state = 'draft_ready'"
                " AND (t.acceptance IN ('review_failed', 'review_inconclusive')"
                "  OR (t.acceptance IN"
                "   ('awaiting_owner', 'review_failed', 'review_inconclusive', 'review_incomplete')"
                "  AND EXISTS (SELECT 1 FROM review_requests q"
                "   WHERE q.execution_id = v.execution_id AND q.state = 'rejected')))"
                " ORDER BY v.created_at DESC LIMIT 1",
                (task_id,),
            )
            if not rows:
                raise ConflictError(
                    "only a draft that failed review, or that you rejected, can be revised"
                )
            budget = self._db.query(
                "SELECT attempt_budget FROM tasks WHERE task_id = ?", (task_id,)
            )[0][0]
            if int(str(budget)) >= 10:
                raise ConflictError("the task has used its largest attempt budget")
            self._start_revision(str(rows[0][0]), "owner")

    def can_rerun_review(self, task_id: str) -> bool:
        """A finished review whose latest reply was malformed, or came from a contributor, may
        run again; a valid or stale reply may not."""
        rows = self._db.query(
            "SELECT p.outcome FROM tasks r"
            " JOIN executions e ON e.task_id = r.task_id"
            " JOIN review_replies p ON p.review_execution = e.execution_id"
            " WHERE r.task_id = ? AND r.kind = 'review' AND r.state = 'draft_ready'"
            " ORDER BY e.attempt DESC LIMIT 1",
            (task_id,),
        )
        return bool(rows) and rows[0][0] in ("malformed", "contributor")

    def revision_sources(self, task_id: str) -> tuple[str, str | None, str] | None:
        """The previous draft, the corrections digest (``None`` after failed checks) and the
        verification of the task's latest revision, or ``None`` if it was never revised.
        The latest is the one that revised the highest attempt: attempts only grow, so a clock
        adjustment can never select an older draft or older corrections."""
        rows = self._db.query(
            "SELECT v.execution_id, v.corrections_digest, v.verification_id"
            " FROM revisions r JOIN verifications v ON v.verification_id = r.verification_id"
            " JOIN executions e ON e.execution_id = v.execution_id"
            " WHERE r.task_id = ? ORDER BY e.attempt DESC LIMIT 1",
            (task_id,),
        )
        if not rows:
            return None
        execution, corrections, verification = rows[0]
        return str(execution), None if corrections is None else str(corrections), str(verification)

    # -- helpers --------------------------------------------------------------------------

    def _insert_verification(self, draft: Draft, checks: str, review_task: str | None) -> str:
        verification_id = new_identifier()
        self._db.execute(
            "INSERT INTO verifications (verification_id, task_id, execution_id, digest, level,"
            " round, checks, review_task, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                verification_id,
                draft.task_id,
                draft.execution_id,
                draft.digest,
                draft.level.value,
                draft.round,
                checks,
                review_task,
                timestamp(self._clock),
            ),
        )
        return verification_id

    def _stopped(self, task_id: str) -> bool:
        """The owner asked this writer, or its goal, to stop."""
        rows = self._db.query(
            "SELECT cancel_requested_at IS NOT NULL FROM tasks WHERE task_id = ?", (task_id,)
        )
        return bool(rows) and bool(rows[0][0])

    def _set_acceptance(self, task_id: str, acceptance: str) -> None:
        self._db.execute(
            "UPDATE tasks SET acceptance = ? WHERE task_id = ? AND kind = 'work'",
            (acceptance, task_id),
        )

    def _start_revision(self, verification_id: str, started_by: str) -> None:
        rows = self._db.query(
            "SELECT t.task_id, t.state, t.revision_round FROM verifications v"
            " JOIN tasks t ON t.task_id = v.task_id WHERE v.verification_id = ?",
            (verification_id,),
        )
        if not rows:
            raise StateError("the verification does not exist")
        task_id, state, round_ = rows[0]
        if state != "draft_ready":
            raise ConflictError("only a finished draft can be revised")
        automatic = started_by == "automatic"
        if automatic and self._stopped(str(task_id)):
            raise ConflictError("a cancelled task is never revised automatically")
        now = timestamp(self._clock)
        self._db.execute(
            "INSERT INTO revisions (verification_id, task_id, started_by, round, started_at)"
            " VALUES (?, ?, ?, ?, ?)",
            (
                verification_id,
                str(task_id),
                started_by,
                int(str(round_)) + 1 if automatic else None,
                now,
            ),
        )
        self._db.execute(
            "UPDATE tasks SET state = 'pending', attempt_budget = attempt_budget + 1,"
            " ended_at = NULL, ready_since = NULL, cancel_requested_at = NULL,"
            " wait_reason = NULL, wait_destination = NULL, acceptance = 'drafting',"
            " revision_round = revision_round + ? WHERE task_id = ?",
            (1 if automatic else 0, str(task_id)),
        )
        self._db.execute(
            "UPDATE verifications SET invalidated_at = ? WHERE task_id = ?"
            " AND invalidated_at IS NULL",
            (now, str(task_id)),
        )
        supersede_requests(self._db, str(task_id), now)


_VERDICTS = {Outcome.PASS: "pass", Outcome.FAIL: "fail", Outcome.INCONCLUSIVE: "inconclusive"}
_ACCEPTANCE = {
    Next.ACCEPT: "accepted",
    Next.AWAIT_OWNER: "awaiting_owner",
    Next.REVIEW_FAILED: "review_failed",
    Next.REVIEW_INCONCLUSIVE: "review_inconclusive",
    Next.REVIEW_INCOMPLETE: "review_incomplete",
}
