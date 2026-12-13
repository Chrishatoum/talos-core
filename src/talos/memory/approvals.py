"""Review requests: the owner approves or rejects exactly the version presented (D-051, D-054,
D-055, F2).

A request binds one version (execution and digest) of a task waiting for the owner. It is
decided once, expires after 24 hours and is superseded by a new version, a cancel or an
abandon. Rows hold ids, digests, closed values and times only.
"""

import hmac
import re
from datetime import UTC, timedelta
from typing import Literal

from talos.errors import ConflictError, StateError
from talos.memory.content import ContentStore
from talos.memory.database import Database
from talos.memory.records import label_columns, new_identifier, parse_time, timestamp
from talos.models import ContentLabel, StrictModel
from talos.sentinel.authorizer import Clock

_WAITING_FOR_OWNER = frozenset(
    {"awaiting_owner", "review_failed", "review_inconclusive", "review_incomplete"}
)
_OVERRIDDEN = frozenset({"review_failed", "review_inconclusive", "review_incomplete"})
_REQUEST_TTL = timedelta(hours=24)
_DIGEST = re.compile(r"[0-9a-f]{64}")
_CODE = re.compile(r"[0-9a-f]{12}")


def _confirmation_code(digest: str) -> str:
    if not _DIGEST.fullmatch(digest):
        raise StateError("a confirmation code needs a digest")
    return digest[:12]


def _code_matches(digest: str, code: str) -> bool:
    if not _CODE.fullmatch(code):
        return False
    return hmac.compare_digest(_confirmation_code(digest), code)


RequestState = Literal["open", "approved", "rejected", "expired", "superseded"]


class ReviewRequest(StrictModel):
    request_id: str
    task_id: str
    execution_id: str
    digest: str
    code: str
    presented_at: str
    expires_at: str
    state: RequestState


_COLUMNS = "request_id, task_id, execution_id, digest, presented_at, expires_at, state"


def supersede_requests(database: Database, task_id: str, now: str) -> None:
    """Mark every open request of the task superseded. Runs in the caller's transaction."""
    database.execute(
        "UPDATE review_requests SET state = 'superseded', decided_at = ?"
        " WHERE task_id = ? AND state = 'open'",
        (now, task_id),
    )


class ApprovalStore:
    def __init__(self, database: Database, content: ContentStore, clock: Clock) -> None:
        self._db = database
        self._content = content
        self._clock = clock

    def present(self, task_id: str) -> ReviewRequest:
        """The open request for the task's current version, opened if there is none. Only a
        draft waiting for the owner is presented."""
        with self._db.transaction():
            current = self._current(task_id)
            if current is None or self._acceptance(task_id) not in _WAITING_FOR_OWNER:
                raise ConflictError("only a draft waiting for your decision can be presented")
            execution_id, digest = current
            now = self._clock()
            for row in self._db.query(
                "SELECT " + _COLUMNS + " FROM review_requests"  # noqa: S608
                " WHERE task_id = ? AND state = 'open'",
                (task_id,),
            ):
                request = _request(row)
                if request.execution_id != execution_id:
                    supersede_requests(self._db, task_id, timestamp(self._clock))
                elif now >= parse_time(request.expires_at):
                    self._close(request.request_id, "expired")
                else:
                    return request
            request_id = new_identifier()
            self._db.execute(
                "INSERT INTO review_requests (" + _COLUMNS + ") VALUES (?, ?, ?, ?, ?, ?, 'open')",  # noqa: S608
                (
                    request_id,
                    task_id,
                    execution_id,
                    digest,
                    timestamp(self._clock),
                    (now + _REQUEST_TTL).astimezone(UTC).isoformat(),
                ),
            )
            return self._load(request_id)

    def approve(
        self, request_id: str, code: str, owner_id: str, *, override_review: bool = False
    ) -> None:
        request = self._open(request_id)
        expired = False
        with self._db.transaction():
            acceptance = self._check(request, code, owner_id)
            if acceptance == "expired":
                expired = True
            else:
                overridden = acceptance in _OVERRIDDEN
                if overridden and not override_review:
                    raise ConflictError(
                        f"the review ended {acceptance}: approving needs --override-review"
                    )
                if override_review and not overridden:
                    raise ConflictError("there is no review outcome to override")
                self._decide(request, "approved", owner_id, acceptance if overridden else None)
                self._db.execute(
                    "UPDATE tasks SET acceptance = 'accepted' WHERE task_id = ?", (request.task_id,)
                )
        if expired:
            raise ConflictError("the review request expired: show the draft again")

    def reject(self, request_id: str, code: str, owner_id: str) -> None:
        """A recorded decision, not an end state: the task keeps waiting for the owner."""
        request = self._open(request_id)
        expired = False
        with self._db.transaction():
            acceptance = self._check(request, code, owner_id)
            if acceptance == "expired":
                expired = True
            else:
                self._decide(request, "rejected", owner_id, None)
        if expired:
            raise ConflictError("the review request expired: show the draft again")

    def confirm_presented(self, request_id: str) -> None:
        """Record that the presentation of an open, unexpired request was written out in
        full (D-065). Only then may a remote interface decide it."""
        with self._db.transaction():
            rows = self._db.query(
                "SELECT state, expires_at FROM review_requests WHERE request_id = ?",
                (request_id,),
            )
            if not rows or rows[0][0] != "open":
                raise ConflictError("the review request is not open")
            if self._clock() >= parse_time(str(rows[0][1])):
                raise ConflictError("the review request expired: show the draft again")
            self._db.execute(
                "UPDATE review_requests SET presented_locally_at = ?"
                " WHERE request_id = ? AND presented_locally_at IS NULL",
                (timestamp(self._clock), request_id),
            )

    def presented_locally(self, request_id: str) -> bool:
        rows = self._db.query(
            "SELECT presented_locally_at FROM review_requests WHERE request_id = ?",
            (request_id,),
        )
        return bool(rows) and rows[0][0] is not None

    def owner_decision(self, task_id: str) -> Literal["approved", "rejected"] | None:
        """The owner's decision on the task's current version, if any. An approval of that
        version outranks an earlier rejection of it; no clock is consulted."""
        current = self._current(task_id)
        if current is None:
            return None
        states = {
            str(row[0])
            for row in self._db.query(
                "SELECT state FROM review_requests WHERE task_id = ? AND execution_id = ?"
                " AND state IN ('approved', 'rejected')",
                (task_id, current[0]),
            )
        }
        if "approved" in states:
            return "approved"
        return "rejected" if states else None

    def record_owner_version(
        self, task_id: str, base_execution: str, data: bytes, label: ContentLabel
    ) -> str:
        """Record ``data`` as the owner's version of a finished draft, edited from
        ``base_execution``, which must still be current (D-052). Earlier verification and open
        requests never carry over. Joins the caller's transaction."""
        digest = self._content.write(data)
        now = timestamp(self._clock)
        level, domains, categories = label_columns(label)
        execution_id = new_identifier()
        with self._db.transaction():
            current = self._current(task_id)
            if current is None or current[0] != base_execution:
                raise ConflictError("the draft changed since you checked it out")
            attempt = int(
                str(
                    self._db.query(
                        "SELECT max(attempt) FROM executions WHERE task_id = ?", (task_id,)
                    )[0][0]
                )
            )
            self._db.execute(
                "INSERT INTO content (digest, size) VALUES (?, ?)"
                " ON CONFLICT (digest) DO UPDATE SET removed_at = NULL",
                (digest, len(data)),
            )
            self._db.execute(
                "INSERT INTO executions (execution_id, task_id, attempt, destination_id,"
                " decision_id, state, status, dropped_events, started_at, ended_at, vendor,"
                " origin) VALUES (?, ?, ?, 'owner', NULL, 'finished', 'success', 0, ?, ?,"
                " 'owner', 'owner')",
                (execution_id, task_id, attempt + 1, now, now),
            )
            self._db.execute(
                "INSERT INTO artifacts (execution_id, digest, classification, domains,"
                " categories, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (execution_id, digest, level, domains, categories, now),
            )
            self._db.execute(
                "INSERT INTO attempt_sources (execution_id, position, kind, source_execution)"
                " VALUES (?, 0, 'previous_draft', ?)",
                (execution_id, base_execution),
            )
            self._db.execute(
                "UPDATE verifications SET invalidated_at = ? WHERE task_id = ?"
                " AND invalidated_at IS NULL",
                (now, task_id),
            )
            supersede_requests(self._db, task_id, now)
            self._db.execute(
                "UPDATE tasks SET acceptance = 'drafting' WHERE task_id = ?", (task_id,)
            )
        return execution_id

    # -- helpers --------------------------------------------------------------------------

    def _open(self, request_id: str) -> ReviewRequest:
        """The request if it is open and unexpired. An expired request is marked so, and that
        mark is committed before the refusal."""
        rows = self._db.query(
            "SELECT " + _COLUMNS + " FROM review_requests WHERE request_id = ?",  # noqa: S608
            (request_id,),
        )
        if not rows:
            raise ConflictError("there is no such review request")
        request = _request(rows[0])
        if request.state != "open":
            raise ConflictError(f"the review request is {request.state}")
        if self._clock() >= parse_time(request.expires_at):
            with self._db.transaction():
                self._close(request_id, "expired")
            raise ConflictError("the review request expired: show the draft again")
        return request

    def _check(self, request: ReviewRequest, code: str, owner_id: str) -> str:
        """Every condition of a decision, inside the deciding transaction. Returns the
        acceptance being decided."""
        state = self._db.query(
            "SELECT state FROM review_requests WHERE request_id = ?", (request.request_id,)
        )
        if state[0][0] != "open":
            raise ConflictError("the review request is no longer open")
        expires = self._db.query(
            "SELECT expires_at FROM review_requests WHERE request_id = ?",
            (request.request_id,),
        )
        if not expires or self._clock() >= parse_time(str(expires[0][0])):
            self._close(request.request_id, "expired")
            return "expired"
        if not _code_matches(request.digest, code):
            raise ConflictError("the confirmation code does not match")
        owner = self._db.query(
            "SELECT g.owner_id FROM tasks t JOIN goals g ON g.goal_id = t.goal_id"
            " WHERE t.task_id = ?",
            (request.task_id,),
        )
        if not owner or str(owner[0][0]) != owner_id:
            raise ConflictError("you are not the owner of this goal")
        current = self._current(request.task_id)
        if current != (request.execution_id, request.digest):
            raise ConflictError("the draft changed since it was presented")
        if not self._content.intact(request.digest):
            raise ConflictError("the presented draft is damaged")
        acceptance = self._acceptance(request.task_id)
        if acceptance not in _WAITING_FOR_OWNER:
            raise ConflictError("the draft is not waiting for your decision")
        return acceptance

    def _decide(
        self, request: ReviewRequest, state: str, owner_id: str, override: str | None
    ) -> None:
        self._db.execute(
            "UPDATE review_requests SET state = ?, decided_at = ?, decided_by = ?,"
            " override_reason = ? WHERE request_id = ? AND state = 'open'",
            (state, timestamp(self._clock), owner_id, override, request.request_id),
        )

    def _close(self, request_id: str, state: str) -> None:
        self._db.execute(
            "UPDATE review_requests SET state = ?, decided_at = ?"
            " WHERE request_id = ? AND state = 'open'",
            (state, timestamp(self._clock), request_id),
        )

    def _current(self, task_id: str) -> tuple[str, str] | None:
        """The task's current version: its highest-numbered successful attempt, for a finished
        work task."""
        rows = self._db.query(
            "SELECT e.execution_id, a.digest FROM tasks t"
            " JOIN executions e ON e.task_id = t.task_id"
            " JOIN artifacts a ON a.execution_id = e.execution_id"
            " WHERE t.task_id = ? AND t.kind = 'work' AND t.state = 'draft_ready'"
            " AND e.status = 'success' ORDER BY e.attempt DESC LIMIT 1",
            (task_id,),
        )
        return (str(rows[0][0]), str(rows[0][1])) if rows else None

    def _acceptance(self, task_id: str) -> str:
        rows = self._db.query("SELECT acceptance FROM tasks WHERE task_id = ?", (task_id,))
        if not rows:
            raise StateError("the task does not exist")
        return str(rows[0][0])

    def _load(self, request_id: str) -> ReviewRequest:
        return _request(
            self._db.query(
                "SELECT " + _COLUMNS + " FROM review_requests WHERE request_id = ?",  # noqa: S608
                (request_id,),
            )[0]
        )


def _request(row: tuple[object, ...]) -> ReviewRequest:
    request_id, task_id, execution_id, digest, presented, expires, state = row
    return ReviewRequest(
        request_id=str(request_id),
        task_id=str(task_id),
        execution_id=str(execution_id),
        digest=str(digest),
        code=_confirmation_code(str(digest)),
        presented_at=str(presented),
        expires_at=str(expires),
        state=state,  # type: ignore[arg-type]
    )


class DisclosureRow(StrictModel):
    request_id: str
    task_id: str
    destination_id: str
    purpose: str
    presentation_digest: str
    grant_expires_at: str
    expires_at: str
    state: RequestState


class DisclosureItem(StrictModel):
    position: int
    digest: str
    label: ContentLabel
    needs: Literal["none", "standing", "exact"]


_DISCLOSURE = (
    "request_id, task_id, destination_id, purpose, presentation_digest, grant_expires_at,"
    " expires_at, state"
)


class DisclosureStore:
    """Presented disclosures and their decisions (D-056). Draft decisions live in
    ``review_requests``; nothing here touches acceptance, and nothing there issues a grant."""

    def __init__(self, database: Database, clock: Clock) -> None:
        self._db = database
        self._clock = clock

    def open(
        self,
        row: DisclosureRow,
        items: tuple[DisclosureItem, ...],
    ) -> None:
        """Record a presentation; any open one for the task is superseded."""
        now = timestamp(self._clock)
        with self._db.transaction():
            self._db.execute(
                "UPDATE disclosure_requests SET state = 'superseded', decided_at = ?"
                " WHERE task_id = ? AND state = 'open'",
                (now, row.task_id),
            )
            self._db.execute(
                "INSERT INTO disclosure_requests (" + _DISCLOSURE + ", presented_at)"  # noqa: S608
                " VALUES (?, ?, ?, ?, ?, ?, ?, 'open', ?)",
                (
                    row.request_id,
                    row.task_id,
                    row.destination_id,
                    row.purpose,
                    row.presentation_digest,
                    row.grant_expires_at,
                    row.expires_at,
                    now,
                ),
            )
            for item in items:
                level, domains, categories = label_columns(item.label)
                self._db.execute(
                    "INSERT INTO disclosure_request_items (request_id, position, digest,"
                    " classification, domains, categories, needs) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (row.request_id, item.position, item.digest, level, domains, categories,
                     item.needs),
                )  # fmt: skip

    def load(self, request_id: str) -> DisclosureRow:
        rows = self._db.query(
            "SELECT " + _DISCLOSURE + " FROM disclosure_requests WHERE request_id = ?",  # noqa: S608
            (request_id,),
        )
        if not rows:
            raise ConflictError("there is no such disclosure request")
        names = _DISCLOSURE.replace(" ", "").split(",")
        return DisclosureRow.model_validate(
            {n: str(v) for n, v in zip(names, rows[0], strict=True)}
        )

    def close(self, request_id: str, state: Literal["expired", "superseded"]) -> None:
        """Mark an open request expired or stale; committed on its own."""
        with self._db.transaction():
            self._db.execute(
                "UPDATE disclosure_requests SET state = ?, decided_at = ?"
                " WHERE request_id = ? AND state = 'open'",
                (state, timestamp(self._clock), request_id),
            )

    def decide(self, request_id: str, state: Literal["approved", "rejected"], owner: str) -> None:
        """Joins the caller's transaction; refuses a request that is no longer open."""
        with self._db.transaction():
            changed = self._db.execute(
                "UPDATE disclosure_requests SET state = ?, decided_at = ?, decided_by = ?"
                " WHERE request_id = ? AND state = 'open'",
                (state, timestamp(self._clock), owner, request_id),
            )
            if changed == 0:
                raise ConflictError("the disclosure request is no longer open")

    def link(self, request_id: str, grant_id: str) -> None:
        self._db.execute(
            "INSERT INTO disclosure_grants (request_id, grant_id) VALUES (?, ?)",
            (request_id, grant_id),
        )
