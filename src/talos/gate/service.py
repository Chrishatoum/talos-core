"""What the owner sees and decides at the gate: drafts, their changes and the inbox (D-051).

Everything shown is sanitized for the terminal; ``write_exact`` gives the exact bytes. Only the
configured owner of a goal sees or decides its drafts, and the inbox carries ids, statuses and
times, never draft text.
"""

import contextlib
import hashlib
import os
from datetime import datetime
from pathlib import Path
from typing import Literal

from talos.council.checks import MAX_DRAFT_BYTES, decode_checks
from talos.errors import ConflictError, StateError, WorkspaceError
from talos.gate.disclosure import DisclosureGate
from talos.gate.display import sanitize, version_diff
from talos.gate.requests import OVERRIDDEN, WAITING_FOR_OWNER
from talos.gate.workspace import GitRunner, Workspace
from talos.memory.approvals import ApprovalStore
from talos.memory.records import label_from, parse_time, timestamp
from talos.memory.recovery import Memory
from talos.memory.scheduling import SchedulingStore
from talos.models import Classification, ContentLabel, StrictModel
from talos.nexus.status import task_status
from talos.sentinel.authorizer import Clock
from talos.sentinel.registry import PolicyRegistry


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
    def __init__(
        self,
        memory: Memory,
        clock: Clock,
        owner_id: str,
        workspace: Workspace | None = None,
        registry: PolicyRegistry | None = None,
    ) -> None:
        self._memory = memory
        self._disclosure = DisclosureGate(memory, clock, owner_id, registry, self._owns_task)
        self._workspace = workspace
        self._db = memory.database
        self._content = memory.content
        self._clock = clock
        self._owner = owner_id
        self._approvals = ApprovalStore(memory.database, memory.content, clock)
        self._scheduling = SchedulingStore(memory.database, memory.content, clock)

    # -- showing --------------------------------------------------------------------------

    def show(self, task_id: str, version: int | None = None) -> str:
        return self.present(task_id, version)[0]

    def confirm_presented(self, request_id: str) -> None:
        """Call only after the presentation was written out in full (D-065)."""
        self._approvals.confirm_presented(request_id)

    def present(self, task_id: str, version: int | None = None) -> tuple[str, str | None]:
        """The header, the change from the previous version and the sanitized draft, and the
        review request it opens. Showing the current version of a draft waiting for the owner
        presents it for a decision; Telegram may decide it only after ``confirm_presented``."""
        text, request_id, _, _ = self.draft_card(task_id, version)
        return text, request_id

    def draft_card(
        self, task_id: str, version: int | None = None
    ) -> tuple[str, str | None, str | None, bool]:
        request_id: str | None = None
        code: str | None = None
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
            request_id = request.request_id
            code = request.code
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
        return "\n".join(lines), request_id, code, facts.acceptance in OVERRIDDEN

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

    # -- disclosures ----------------------------------------------------------------------

    def show_disclosure(self, task_id: str, grant_hours: int = 24) -> str:
        return self._disclosure.show(task_id, grant_hours)

    def present_disclosure(self, task_id: str, hours: int) -> tuple[str, str, str]:
        return self._disclosure.present(task_id, hours)

    def approve_disclosure(self, request_id: str, code: str) -> tuple[str, ...]:
        return self._disclosure.approve(request_id, code)

    def reject_disclosure(self, request_id: str, code: str) -> None:
        self._disclosure.reject(request_id, code)

    # -- workspace ------------------------------------------------------------------------

    def checkout(self, task_id: str, *, discard_edits: bool = False) -> Path:
        """Write the current version to the goal's directory. Refuses to replace a file that
        differs from what TALOS last wrote there, unless ``discard_edits``. For a goal with
        authorized checkpoints, every version not yet committed is committed first."""
        space = self._space()
        versions = self._versions(task_id)
        current = versions[-1]
        goal_id = self._goal_of(task_id)
        path = space.draft_path(goal_id, task_id, self._is_json(task_id))
        existing = space.read(path)
        if existing is not None and not discard_edits and existing != self._read(current):
            written = self._db.query(
                "SELECT written_digest FROM workspace_checkouts WHERE task_id = ?", (task_id,)
            )
            if not written or hashlib.sha256(existing).hexdigest() != str(written[0][0]):
                raise ConflictError(
                    "the file has changes you made: import them, or pass --discard-edits"
                )
        if self._authorized(goal_id):
            self.sync(goal_id)
        space.ensure(goal_id)
        space.write(path, self._read(current))
        with self._db.transaction():
            self._db.execute(
                "INSERT INTO workspace_checkouts (task_id, execution_id, digest, written_digest,"
                " checked_out_at) VALUES (?, ?, ?, ?, ?) ON CONFLICT (task_id) DO UPDATE SET"
                " execution_id = excluded.execution_id, digest = excluded.digest,"
                " written_digest = excluded.written_digest,"
                " checked_out_at = excluded.checked_out_at",
                (task_id, current.execution_id, current.digest, current.digest, self._now()),
            )
        return path

    def import_draft(self, task_id: str, classification: Classification | None = None) -> str:
        """Record the edited file as a new version written by the owner. It approves nothing
        and never carries earlier verification or approval over (R2, R6). The file is read
        once; the recorded bytes are what any checkpoint commits (F4)."""
        space = self._space()
        versions = self._versions(task_id)
        current = versions[-1]
        goal_id = self._goal_of(task_id)
        base = self._db.query(
            "SELECT execution_id, digest FROM workspace_checkouts WHERE task_id = ?", (task_id,)
        )
        if not base:
            raise ConflictError("check the draft out before importing it")
        if str(base[0][0]) != current.execution_id:
            raise ConflictError("the draft changed since you checked it out")
        data = space.read(space.draft_path(goal_id, task_id, self._is_json(task_id)))
        if data is None:
            raise ConflictError("the draft file is missing")
        if not data or len(data) > MAX_DRAFT_BYTES:
            raise ConflictError("an edit must hold between 1 byte and 1 MiB")
        digest = hashlib.sha256(data).hexdigest()
        if digest == str(base[0][1]):
            raise ConflictError("the file has no changes to import")
        label = self._raised(current.execution_id, classification)
        with self._db.transaction():
            self._require_editable(task_id)
            execution = self._approvals.record_owner_version(
                task_id, current.execution_id, data, label
            )
            for (review,) in self._db.query(
                "SELECT r.task_id FROM tasks r JOIN executions e"
                " ON e.execution_id = r.reviews_execution"
                " WHERE r.kind = 'review' AND e.task_id = ? AND r.state IN ('pending', 'running')",
                (task_id,),
            ):
                self._scheduling.request_cancel(str(review))
            self._db.execute(
                "UPDATE workspace_checkouts SET execution_id = ?, digest = ?, written_digest = ?,"
                " checked_out_at = ? WHERE task_id = ?",
                (execution, digest, digest, self._now(), task_id),
            )
        if self._authorized(goal_id):
            # On failure the version stays a pending checkpoint; workspace sync retries it.
            with contextlib.suppress(WorkspaceError):
                self.sync(goal_id)
        return execution

    def pending_checkpoints(self, goal_id: str) -> int:
        """Versions of an authorized goal that have no checkpoint yet."""
        if not self._authorized(goal_id):
            return 0
        return int(
            str(
                self._db.query(
                    "SELECT count(*) FROM executions e JOIN tasks t ON t.task_id = e.task_id"
                    " JOIN artifacts a ON a.execution_id = e.execution_id"
                    " WHERE t.goal_id = ? AND t.kind = 'work' AND e.status = 'success'"
                    " AND NOT EXISTS (SELECT 1 FROM workspace_commits c"
                    "  WHERE c.execution_id = e.execution_id)",
                    (goal_id,),
                )[0][0]
            )
        )

    def authorize(self, goal_id: str) -> None:
        """Turn on Git checkpoints for one goal: its directory becomes a private repository."""
        self._own_goal(goal_id)
        git = self._git()
        directory = self._space().ensure(goal_id)
        git.init(directory)
        self._set_checkpoints(goal_id, on=True)

    def revoke(self, goal_id: str) -> None:
        """Stop future checkpoints. History stays until the goal's workspace is deleted."""
        self._own_goal(goal_id)
        self._set_checkpoints(goal_id, on=False)

    def delete_workspace(self, goal_id: str, confirm: str) -> None:
        """Delete one goal's workspace and checkpoint history after an exact confirmation."""
        self._own_goal(goal_id)
        if confirm != goal_id:
            raise ConflictError("workspace deletion requires the matching goal id")
        with self._db.transaction():
            self._db.execute(
                "INSERT INTO workspace_cleanups (goal_id, requested_at)"
                " VALUES (?, ?) ON CONFLICT(goal_id) DO UPDATE SET"
                " requested_at = excluded.requested_at",
                (goal_id, self._now()),
            )
        self._space().remove_goal_dir(goal_id)
        with self._db.transaction():
            self._db.execute("DELETE FROM workspace_commits WHERE goal_id = ?", (goal_id,))
            self._db.execute(
                "DELETE FROM workspace_checkouts WHERE task_id IN"
                " (SELECT task_id FROM tasks WHERE goal_id = ?)",
                (goal_id,),
            )
            self._db.execute("DELETE FROM workspace_goals WHERE goal_id = ?", (goal_id,))
            self._db.execute("DELETE FROM workspace_cleanups WHERE goal_id = ?", (goal_id,))

    def repair_workspace(self, goal_id: str) -> int:
        """Make an older goal workspace owner-only (Phase 8 backups refuse shared files).
        Changes permissions only; drafts, edits and checkpoint history stay as they are."""
        self._own_goal(goal_id)
        return self._space().repair_permissions(goal_id)

    def sync(self, goal_id: str) -> int:
        """Commit every version of the goal that has no checkpoint yet, in order, from the
        content store. Creates no version. Returns the commits made."""
        self._own_goal(goal_id)
        if not self._authorized(goal_id):
            raise WorkspaceError("checkpoints are not authorized for this goal")
        git = self._git()
        directory = self._space().ensure(goal_id)
        git.init(directory)
        made = 0
        for task_id, ext in self._goal_tasks(goal_id):
            for version in self._versions(task_id):
                if self._db.query(
                    "SELECT 1 FROM workspace_commits WHERE execution_id = ?",
                    (version.execution_id,),
                ):
                    continue
                author = "owner" if version.author == "you" else "TALOS"
                message = (
                    f"task {task_id} v{version.number} by {author} digest {version.digest[:12]}"
                    f"\n\nexecution {version.execution_id}\n"
                )
                commit = git.commit_bytes(
                    directory, f"{task_id}.{ext}", self._read(version), message
                )
                with self._db.transaction():
                    self._db.execute(
                        "INSERT INTO workspace_commits (execution_id, goal_id, commit_id,"
                        " committed_at) VALUES (?, ?, ?, ?)",
                        (version.execution_id, goal_id, commit, self._now()),
                    )
                made += 1
        return made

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

    def _now(self) -> str:
        return timestamp(self._clock)

    def _space(self) -> Workspace:
        if self._workspace is None:
            raise WorkspaceError("the draft workspace is not configured")
        return self._workspace

    def _git(self) -> GitRunner:
        git = self._space().git
        if git is None:
            raise WorkspaceError("git was not found: checkpoints are unavailable")
        return git

    def _owns_task(self, task_id: str) -> None:
        owner = self._db.query(
            "SELECT g.owner_id FROM tasks t JOIN goals g ON g.goal_id = t.goal_id"
            " WHERE t.task_id = ?",
            (task_id,),
        )
        if not owner or str(owner[0][0]) != self._owner:
            raise ConflictError("there is no such task of yours")

    def _own_goal(self, goal_id: str) -> None:
        owner = self._db.query("SELECT owner_id FROM goals WHERE goal_id = ?", (goal_id,))
        if not owner or str(owner[0][0]) != self._owner:
            raise ConflictError("there is no such goal of yours")

    def _goal_of(self, task_id: str) -> str:
        return str(self._db.query("SELECT goal_id FROM tasks WHERE task_id = ?", (task_id,))[0][0])

    def _authorized(self, goal_id: str) -> bool:
        rows = self._db.query(
            "SELECT checkpoints FROM workspace_goals WHERE goal_id = ?", (goal_id,)
        )
        return bool(rows) and rows[0][0] == 1

    def _set_checkpoints(self, goal_id: str, *, on: bool) -> None:
        with self._db.transaction():
            self._db.execute(
                "INSERT INTO workspace_goals (goal_id, checkpoints, changed_at, changed_by)"
                " VALUES (?, ?, ?, ?) ON CONFLICT (goal_id) DO UPDATE SET"
                " checkpoints = excluded.checkpoints, changed_at = excluded.changed_at,"
                " changed_by = excluded.changed_by",
                (goal_id, 1 if on else 0, self._now(), self._owner),
            )

    def _require_editable(self, task_id: str) -> None:
        """A finished work draft that no downstream work task has started from. Review tasks
        are not downstream work: a finished or running review never blocks an edit (F1)."""
        state = self._db.query(
            "SELECT state FROM tasks WHERE task_id = ? AND kind = 'work'", (task_id,)
        )
        if not state or state[0][0] != "draft_ready":
            raise ConflictError("only a finished draft can be edited; a revision may be running")
        started = self._db.query(
            "SELECT 1 FROM tasks t WHERE t.kind = 'work' AND t.task_id IN ("
            " SELECT task_id FROM dependencies WHERE depends_on = ?"
            " UNION SELECT task_id FROM task_inputs WHERE depends_on = ?)"
            " AND EXISTS (SELECT 1 FROM executions e WHERE e.task_id = t.task_id)",
            (task_id, task_id),
        )
        if started:
            raise ConflictError(
                "a downstream task has started from this draft: its version is kept as it is"
            )

    def _raised(self, execution_id: str, classification: Classification | None) -> ContentLabel:
        """The base version's label, with a classification that may rise but never fall."""
        row = self._db.query(
            "SELECT classification, domains, categories FROM artifacts WHERE execution_id = ?",
            (execution_id,),
        )[0]
        label = label_from(*row)
        if classification is None:
            return label
        order = list(Classification)
        if label.classification is not None and order.index(classification) < order.index(
            label.classification
        ):
            raise ConflictError("an edit's classification may rise, never fall")
        return label.model_copy(update={"classification": classification})

    def _is_json(self, task_id: str) -> bool:
        rows = self._db.query("SELECT checks_digest FROM tasks WHERE task_id = ?", (task_id,))
        if not rows or rows[0][0] is None:
            return False
        return decode_checks(self._content.read(str(rows[0][0]))).format == "json"

    def _goal_tasks(self, goal_id: str) -> list[tuple[str, str]]:
        """Work tasks of the goal with at least one version, and their file extension."""
        rows = self._db.query(
            "SELECT t.task_id FROM tasks t WHERE t.goal_id = ? AND t.kind = 'work'"
            " AND EXISTS (SELECT 1 FROM executions e JOIN artifacts a"
            "  ON a.execution_id = e.execution_id"
            "  WHERE e.task_id = t.task_id AND e.status = 'success')"
            " ORDER BY t.created_at, t.task_id",
            (goal_id,),
        )
        return [(str(t), "json" if self._is_json(str(t)) else "md") for (t,) in rows]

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
