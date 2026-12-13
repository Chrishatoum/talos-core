"""What the owner sees and decides at the gate: drafts, their changes and the inbox (D-051).

Everything shown is sanitized for the terminal; ``write_exact`` gives the exact bytes. Only the
configured owner of a goal sees or decides its drafts, and the inbox carries ids, statuses and
times, never draft text.
"""

import os
from datetime import datetime
from pathlib import Path
from typing import Literal

from talos.errors import ConflictError, StateError
from talos.gate.display import sanitize, version_diff
from talos.gate.requests import OVERRIDDEN, WAITING_FOR_OWNER
from talos.memory.approvals import ApprovalStore
from talos.memory.records import label_from, parse_time
from talos.memory.recovery import Memory
from talos.memory.scheduling import SchedulingStore
from talos.models import StrictModel
from talos.nexus.status import task_status
from talos.sentinel.authorizer import Clock


class InboxEntry(StrictModel):
    goal_id: str
    task_id: str
    status: str
    request_id: str | None
    expires_at: datetime | None
    kind: Literal["draft", "disclosure"]


class Version(StrictModel):
    number: int
    execution_id: str
    author: str
    digest: str
    label: str


class GateService:
    def __init__(self, memory: Memory, clock: Clock, owner_id: str) -> None:
        self._memory = memory
        self._db = memory.database
        self._content = memory.content
        self._clock = clock
        self._owner = owner_id
        self._approvals = ApprovalStore(memory.database, memory.content, clock)
        self._scheduling = SchedulingStore(memory.database, memory.content, clock)

    # -- showing --------------------------------------------------------------------------

    def show(self, task_id: str, version: int | None = None) -> str:
        """The header, the change from the previous version and the sanitized draft. Showing
        the current version of a draft waiting for the owner presents it for a decision."""
        versions = self._versions(task_id)
        chosen = self._pick(versions, version)
        facts = self._scheduling.facts(task_id)
        status = task_status(facts, lambda destination: False, None)
        lines = [
            f"task {task_id}  goal {facts.goal_id}",
            f"version v{chosen.number} of {len(versions)}  author {chosen.author}",
            f"digest {chosen.digest}",
            f"label {chosen.label}",
            f"review {self._outcome(chosen.execution_id)}",
            f"status {status}",
        ]
        current = chosen.number == len(versions)
        if current and facts.acceptance in WAITING_FOR_OWNER:
            request = self._approvals.present(task_id)
            expires = parse_time(request.expires_at).astimezone().strftime("%Y-%m-%d %H:%M %Z")
            lines.append(
                f"review request {request.request_id}  code {request.code}  expires {expires}"
            )
            if facts.acceptance in OVERRIDDEN:
                lines.append(
                    f"the review ended {facts.acceptance}: approving needs --override-review"
                    " and is recorded as an override; the draft is never shown as verified"
                )
        data = self._read(chosen)
        if chosen.number > 1:
            previous = versions[chosen.number - 2]
            lines.append("")
            lines.append(
                version_diff(
                    self._read(previous), data, f"v{previous.number}", f"v{chosen.number}"
                ).rstrip("\n")
            )
        lines.append("")
        lines.append(f"--- draft v{chosen.number} ---")
        lines.append(sanitize(data))
        return "\n".join(lines)

    def diff(self, task_id: str, from_: int | None, to: int | None) -> str:
        versions = self._versions(task_id)
        new = self._pick(versions, to)
        number = new.number - 1 if from_ is None else from_
        old = None if number == 0 else self._pick(versions, number)
        return version_diff(
            None if old is None else self._read(old),
            self._read(new),
            "empty" if old is None else f"v{old.number}",
            f"v{new.number}",
        )

    def write_exact(self, task_id: str, version: int | None, target: Path) -> None:
        """The exact bytes to a new file, private to the owner. Never overwrites."""
        chosen = self._pick(self._versions(task_id), version)
        data = self._read(chosen)
        try:
            descriptor = os.open(
                target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600
            )
        except FileExistsError:
            raise ConflictError("the output file exists; choose a new name") from None
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(data)

    # -- deciding -------------------------------------------------------------------------

    def approve(self, request_id: str, code: str, *, override_review: bool = False) -> str:
        self._approvals.approve(request_id, code, self._owner, override_review=override_review)
        task_id = str(
            self._db.query(
                "SELECT task_id FROM review_requests WHERE request_id = ?", (request_id,)
            )[0][0]
        )
        return task_status(self._scheduling.facts(task_id), lambda destination: False, None)

    def reject(self, request_id: str, code: str) -> None:
        self._approvals.reject(request_id, code, self._owner)

    # -- inbox ----------------------------------------------------------------------------

    def inbox(self) -> tuple[InboxEntry, ...]:
        """Every task of the owner's goals that waits for the owner: a draft decision or a
        disclosure approval. Ids, statuses and times only."""
        rows = self._db.query(
            "SELECT t.task_id, t.goal_id, CASE WHEN t.state = 'draft_ready' THEN 'draft'"
            " ELSE 'disclosure' END FROM tasks t JOIN goals g ON g.goal_id = t.goal_id"
            " WHERE g.owner_id = ? AND ((t.kind = 'work' AND t.state = 'draft_ready'"
            "  AND t.acceptance IN ('awaiting_owner', 'review_failed', 'review_inconclusive',"
            "  'review_incomplete'))"
            "  OR (t.state = 'pending' AND t.wait_reason = 'awaiting_approval'))"
            " ORDER BY t.created_at, t.task_id",
            (self._owner,),
        )
        now = self._clock()
        entries: list[InboxEntry] = []
        for task, goal, kind in rows:
            table = "review_requests" if kind == "draft" else "disclosure_requests"
            open_ = self._db.query(
                f"SELECT request_id, expires_at FROM {table}"  # noqa: S608
                " WHERE task_id = ? AND state = 'open'",
                (str(task),),
            )
            request_id: str | None = None
            expires: datetime | None = None
            if open_ and parse_time(open_[0][1]) > now:
                request_id, expires = str(open_[0][0]), parse_time(open_[0][1])
            facts = self._scheduling.facts(str(task))
            entries.append(
                InboxEntry(
                    goal_id=str(goal),
                    task_id=str(task),
                    status=task_status(facts, lambda destination: False, None),
                    request_id=request_id,
                    expires_at=expires,
                    kind="draft" if kind == "draft" else "disclosure",
                )
            )
        return tuple(entries)

    # -- helpers --------------------------------------------------------------------------

    def _versions(self, task_id: str) -> list[Version]:
        owner = self._db.query(
            "SELECT g.owner_id FROM tasks t JOIN goals g ON g.goal_id = t.goal_id"
            " WHERE t.task_id = ? AND t.kind = 'work'",
            (task_id,),
        )
        if not owner or str(owner[0][0]) != self._owner:
            raise ConflictError("there is no such draft of yours")
        rows = self._db.query(
            "SELECT e.execution_id, e.origin, e.destination_id, a.digest, a.classification,"
            " a.domains, a.categories FROM executions e"
            " JOIN artifacts a ON a.execution_id = e.execution_id"
            " WHERE e.task_id = ? AND e.status = 'success' ORDER BY e.attempt",
            (task_id,),
        )
        if not rows:
            raise ConflictError("the task has no draft yet")
        versions = []
        for number, (execution, origin, destination, digest, level, domains, cats) in enumerate(
            rows, start=1
        ):
            label = label_from(level, domains, cats)
            classification = (
                "unclassified" if label.classification is None else (label.classification.value)
            )
            versions.append(
                Version(
                    number=number,
                    execution_id=str(execution),
                    author="you" if origin == "owner" else str(destination),
                    digest=str(digest),
                    label=f"{classification} {','.join(sorted(label.domains))}"
                    f" {','.join(sorted(label.categories))}",
                )
            )
        return versions

    @staticmethod
    def _pick(versions: list[Version], number: int | None) -> Version:
        if number is None:
            return versions[-1]
        if not 1 <= number <= len(versions):
            raise ConflictError(f"there is no version v{number}")
        return versions[number - 1]

    def _read(self, version: Version) -> bytes:
        if not self._content.intact(version.digest):
            raise StateError(f"version v{version.number} is damaged")
        return self._content.read(version.digest)

    def _outcome(self, execution_id: str) -> str:
        rows = self._db.query(
            "SELECT checks, verdict, level FROM verifications WHERE execution_id = ?",
            (execution_id,),
        )
        if not rows:
            return "not checked"
        checks, verdict, level = rows[0]
        review = "no independent review" if verdict is None else f"independent review {verdict}"
        return f"level {level}, checks {checks}, {review}"
