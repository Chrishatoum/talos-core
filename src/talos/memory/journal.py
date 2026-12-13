"""Attempts and outcomes in the state database.

Content stays in files: the database holds ids, closed values, times, digests and counts.
An attempt that is ``calling`` may or may not have reached its provider; nothing here ever
runs it again.
"""

from collections.abc import Callable

from talos.errors import ConflictError, StateError
from talos.forge.contract import ProviderStatus, Usage
from talos.forge.journal import AttemptOutcome, AttemptSource, Authorization
from talos.memory.content import ContentStore
from talos.memory.database import Database
from talos.memory.records import label_columns, new_identifier, timestamp
from talos.sentinel.authorizer import Clock
from talos.sentinel.policy import Decision


class SqliteJournal:
    def __init__(self, database: Database, content: ContentStore, clock: Clock) -> None:
        self._db = database
        self._content = content
        self._clock = clock

    @property
    def binding(self) -> Database:
        return self._db

    # -- begin ---------------------------------------------------------------------------

    def begin(
        self,
        task_id: str,
        destination_id: str,
        decide: Callable[[], Decision],
        *,
        vendor: str | None = None,
        sources: tuple[AttemptSource, ...] = (),
    ) -> Authorization:
        with self._db.transaction(outermost=True):
            self._require_dispatchable(task_id)
            self._require_sources(sources)
            decision = decide()
            decision_id = self._save_decision(task_id, decision)
            if not decision.allowed:
                return Authorization(decision, None)
            attempts = self._db.query(
                "SELECT count(*) FROM executions WHERE task_id = ?", (task_id,)
            )
            execution_id = new_identifier()
            now = timestamp(self._clock)
            columns = (
                execution_id,
                task_id,
                int(str(attempts[0][0])) + 1,
                destination_id,
                decision_id,
                now,
            )
            if vendor is None:  # lineage unknown; also the only form older schemas accept
                self._db.execute(
                    "INSERT INTO executions (execution_id, task_id, attempt, destination_id,"
                    " decision_id, state, dropped_events, started_at)"
                    " VALUES (?, ?, ?, ?, ?, 'calling', 0, ?)",
                    columns,
                )
            else:
                self._db.execute(
                    "INSERT INTO executions (execution_id, task_id, attempt, destination_id,"
                    " decision_id, state, dropped_events, started_at, vendor)"
                    " VALUES (?, ?, ?, ?, ?, 'calling', 0, ?, ?)",
                    (*columns, vendor),
                )
            for position, source in enumerate(sources):
                corrections = source.kind == "corrections"
                self._db.execute(
                    "INSERT INTO attempt_sources (execution_id, position, kind, source_execution,"
                    " source_verification) VALUES (?, ?, ?, ?, ?)",
                    (
                        execution_id,
                        position,
                        source.kind,
                        None if corrections else source.reference,
                        source.reference if corrections else None,
                    ),
                )
            self._db.execute("UPDATE tasks SET state = 'running' WHERE task_id = ?", (task_id,))
            return Authorization(decision, execution_id)

    def _require_dispatchable(self, task_id: str) -> None:
        rows = self._db.query(
            "SELECT t.state, t.attempt_budget, t.requirements_digest, t.criteria_digest,"
            " g.text_digest, (SELECT count(*) FROM executions e WHERE e.task_id = t.task_id"
            "  AND e.decision_id IS NOT NULL)"
            " FROM tasks t JOIN goals g ON g.goal_id = t.goal_id WHERE t.task_id = ?",
            (task_id,),
        )
        if not rows:
            raise StateError("the task does not exist")
        state, budget, requirements, criteria, text, used = rows[0]
        if state != "pending":
            raise ConflictError("only a pending task can be dispatched")
        if int(str(used)) >= int(str(budget)):
            raise ConflictError("the task has no attempts left")
        for digest in (requirements, criteria, text):
            if not self._content.intact(str(digest)):
                raise StateError("the content this task needs is missing or damaged")

    def _require_sources(self, sources: tuple[AttemptSource, ...]) -> None:
        """Every source must be a finished draft, or a verification with a verdict."""
        for source in sources:
            if source.kind == "corrections":
                rows = self._db.query(
                    "SELECT 1 FROM verifications WHERE verification_id = ? AND verdict IS NOT NULL",
                    (source.reference,),
                )
            else:
                rows = self._db.query(
                    "SELECT 1 FROM executions e JOIN artifacts a"
                    " ON a.execution_id = e.execution_id"
                    " WHERE e.execution_id = ? AND e.state = 'finished'",
                    (source.reference,),
                )
            if not rows:
                raise StateError("an attempt source does not exist")

    def _save_decision(self, task_id: str, decision: Decision) -> int:
        self._db.execute(
            "INSERT INTO decisions (task_id, allowed, reason, destination_id, purpose, decided_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (
                task_id,
                int(decision.allowed),
                decision.reason.value,
                decision.destination_id,
                None if decision.purpose is None else decision.purpose.value,
                timestamp(self._clock),
            ),
        )
        decision_id = int(str(self._db.query("SELECT last_insert_rowid()")[0][0]))
        for position, digest in enumerate(decision.content_digests):
            self._db.execute(
                "INSERT INTO decision_digests (decision_id, position, digest) VALUES (?, ?, ?)",
                (decision_id, position, digest),
            )
        for grant_id in dict.fromkeys(decision.grant_ids):
            self._db.execute(
                "INSERT INTO decision_grants (decision_id, grant_id, consumed) VALUES (?, ?, ?)",
                (decision_id, grant_id, int(grant_id in decision.consumed_grant_ids)),
            )
        return decision_id

    # -- finish --------------------------------------------------------------------------

    def finish(self, execution_id: str, outcome: AttemptOutcome) -> None:
        if outcome.status is ProviderStatus.BUSY:
            raise StateError("busy is not the outcome of an attempt")
        if (outcome.status is ProviderStatus.SUCCESS) != (outcome.output is not None):
            raise StateError("a draft belongs to a successful outcome and to nothing else")
        columns = label_columns(outcome.output.label) if outcome.output else None
        row = self._execution(execution_id)
        if row[0] == "finished":
            self._require_same_outcome(execution_id, outcome)
            return
        if row[0] != "calling":
            raise ConflictError("the attempt was interrupted and cannot be finished")
        digest = self._content.write(outcome.output.content) if outcome.output else None
        with self._db.transaction(outermost=True):
            now = timestamp(self._clock)
            changed = self._db.execute(
                "UPDATE executions SET state = 'finished', status = ?, dropped_events = ?,"
                " ended_at = ? WHERE execution_id = ? AND state = 'calling'",
                (outcome.status.value, outcome.dropped_events, now, execution_id),
            )
            if changed != 1:
                raise ConflictError("the attempt is no longer unfinished")
            for sequence, event in enumerate(outcome.events):
                self._db.execute(
                    "INSERT INTO execution_events (execution_id, sequence, kind, output_bytes)"
                    " VALUES (?, ?, ?, ?)",
                    (execution_id, sequence, event.kind.value, event.output_bytes),
                )
            if outcome.output is not None and digest is not None and columns is not None:
                self._db.execute(
                    "INSERT INTO content (digest, size) VALUES (?, ?)"
                    " ON CONFLICT (digest) DO UPDATE SET removed_at = NULL",
                    (digest, len(outcome.output.content)),
                )
                self._db.execute(
                    "INSERT INTO artifacts (execution_id, digest, classification, domains,"
                    " categories, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                    (execution_id, digest, *columns, now),
                )
                self._db.execute(
                    "INSERT INTO artifact_inputs (execution_id, position, digest)"
                    " SELECT ?, d.position, d.digest FROM executions e"
                    " JOIN decision_digests d ON d.decision_id = e.decision_id"
                    " WHERE e.execution_id = ?",
                    (execution_id, execution_id),
                )
            usage = outcome.usage or Usage()
            self._db.execute(
                "INSERT INTO observations (execution_id, destination_id, observed_at,"
                " input_tokens, output_tokens, retry_after_seconds)"
                " SELECT ?, destination_id, ?, ?, ?, ? FROM executions WHERE execution_id = ?",
                (
                    execution_id,
                    now,
                    usage.input_tokens,
                    usage.output_tokens,
                    outcome.retry_after_seconds,
                    execution_id,
                ),
            )
            task_state = "draft_ready" if outcome.status is ProviderStatus.SUCCESS else "failed"
            changed = self._db.execute(
                "UPDATE tasks SET state = ?, ended_at = ? WHERE task_id = ? AND state = 'running'",
                (task_state, now, str(row[1])),
            )
            if changed != 1:
                raise StateError("the task is not running")

    def _execution(self, execution_id: str) -> tuple[object, ...]:
        rows = self._db.query(
            "SELECT state, task_id FROM executions WHERE execution_id = ?", (execution_id,)
        )
        if not rows:
            raise StateError("the attempt does not exist")
        return rows[0]

    def _require_same_outcome(self, execution_id: str, outcome: AttemptOutcome) -> None:
        stored = self._db.query(
            "SELECT status, dropped_events FROM executions WHERE execution_id = ?", (execution_id,)
        )[0]
        events = [
            (str(k), None if b is None else int(str(b)))
            for k, b in self._db.query(
                "SELECT kind, output_bytes FROM execution_events WHERE execution_id = ?"
                " ORDER BY sequence",
                (execution_id,),
            )
        ]
        observation = self._db.query(
            "SELECT input_tokens, output_tokens, retry_after_seconds FROM observations"
            " WHERE execution_id = ?",
            (execution_id,),
        )
        artifact = self._db.query(
            "SELECT digest, classification, domains, categories FROM artifacts"
            " WHERE execution_id = ?",
            (execution_id,),
        )
        usage = outcome.usage or Usage()
        same = (
            stored == (outcome.status.value, outcome.dropped_events)
            and events == [(e.kind.value, e.output_bytes) for e in outcome.events]
            and observation
            == [(usage.input_tokens, usage.output_tokens, outcome.retry_after_seconds)]
            and artifact
            == (
                [(outcome.output.digest, *label_columns(outcome.output.label))]
                if outcome.output is not None
                else []
            )
        )
        if not same:
            raise ConflictError("the attempt already finished with a different outcome")

    # -- interrupt -----------------------------------------------------------------------

    def interrupt(self, execution_id: str) -> None:
        with self._db.transaction():
            row = self._execution(execution_id)
            if row[0] == "interrupted":
                return
            if row[0] != "calling":
                raise ConflictError("a finished attempt cannot be interrupted")
            now = timestamp(self._clock)
            self._db.execute(
                "UPDATE executions SET state = 'interrupted', ended_at = ? WHERE execution_id = ?",
                (now, execution_id),
            )
            self._db.execute(
                "UPDATE tasks SET state = 'interrupted' WHERE task_id = ? AND state = 'running'",
                (str(row[1]),),
            )
