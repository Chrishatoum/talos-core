# Phase 3 Durable Memory Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** TALOS saves goals, tasks, attempts, drafts, grants and decisions, and after a restart can say what finished, what was interrupted and which approvals are used.

**Architecture:** A new `memory/` package owns one SQLite database and a directory of content files under the state root. The dispatcher records every attempt through an interface: the disclosure check, grant spending and attempt record commit together before the provider is called.

**Tech Stack:** Python 3.12+ standard library (`sqlite3`, `fcntl`, `hashlib`), Pydantic, pytest. No new dependencies.

**Spec:** [phase-3-durable-memory.md](phase-3-durable-memory.md). SAFETY.md is normative.

## Global Constraints
- Synthetic data in temporary directories only. No provider, credential or personal data.
- A provider is never called before the attempt, decision and grant spending are committed.
- Nothing runs again on its own. No restart makes a spent or revoked grant usable.
- No content, error text or free text in the database. `SECRET` content is never stored.
- Unknown values stay `NULL`, never zero.
- A damaged, unknown or partly missing database stops TALOS. Nothing is repaired or recreated.
- Only `memory/database.py` imports `sqlite3`. `sentinel` and `forge` do not import `memory`.
- SQLite 3.37 or newer. `journal_mode=WAL`, `foreign_keys=ON`, `synchronous=FULL`,
  `fullfsync=ON`, `checkpoint_fullfsync=ON`, `secure_delete=ON`.
- State errors are `StateError` with fixed messages, raised `from None`.
- Times are timezone-aware UTC, stored as ISO 8601 text, from an injected clock.
- Retention: content 30 days and history 180 days after a goal ends; manual purge only.
- macOS is the tested platform. Ubuntu is unverified.
- Commits are local to `phase-3`, with no assistant attribution. No push or merge.

## Choices this plan adds to the design
| # | Choice | Consequence |
|---|---|---|
| P1 | A cancelled attempt is saved as `interrupted`, whether a caller or a shutdown cancelled it. | TALOS cannot tell the two apart. |
| P2 | Only a `pending` task can be dispatched. | A task gets one attempt until Phase 4 adds retries. |
| P3 | A goal has ended when every task is `draft_ready`, `failed` or `cancelled`. | Unreviewed drafts expire after 30 days. Goals with an interrupted task are kept until Phase 4 can resolve them. |
| P4 | A database with no applied migration is set up only if there are no content files and, when the database file is missing, no log files. | A deleted database with leftover files stops TALOS. |
| P5 | The dispatcher requires a journal. | There is no unrecorded route to a provider. |

## Review Focus
- The commit before a call fails (disk full): no call, and the grant is still usable.
- TALOS is killed between writing a draft file and committing its row: the attempt becomes
  interrupted and the file is removed.
- The database file is deleted while content or log files remain: TALOS refuses to start.
- Two goals share identical content and one expires: the file stays.
- A grant row is edited into an invalid shape: the check fails closed.

Each has a test in the task that owns it (Tasks 6, 8, 2, 9, 5).

## File structure
| File (under `src/talos/` unless noted) | Responsibility |
|---|---|
| `files.py` | Private directories and durable writes, shared with the run ledger |
| `memory/database.py` | Open, lock, migrate, transactions, integrity |
| `memory/migrations/0001_initial.sql` | Schema |
| `memory/content.py` | Content files named by digest |
| `memory/records.py` | Goals, tasks, dependencies and their states |
| `memory/grants.py` | Durable grant store |
| `memory/journal.py` | Attempts and outcomes |
| `memory/recovery.py` | Open everything and reconcile |
| `memory/retention.py` | Purge |
| `forge/journal.py` | The interface the dispatcher records through |
| `sentinel/grants.py` | Adds the `Grants` interface |
| `forge/dispatcher.py`, `sentinel/authorizer.py`, `__main__.py`, `errors.py` | Wiring |
| `tests/memory_world.py` | Temporary memory, clock and synthetic goal and task builders |
| `tests/fakes/crasher.py` | A TALOS process that exits at a named point |

Every command runs from the repository root with `uv run --offline --locked`. Each task ends
with `pytest`, `ruff check .`, `ruff format --check .` and `mypy` all passing.

---

### Task 1: Shared private file helpers
**Files:** Create `src/talos/files.py`, `tests/unit/test_files.py`. Modify
`src/talos/forge/ledger.py`, `tests/unit/test_ledger.py`.

**Produces:**
- `ensure_private_directory(path: Path) -> bool`: creates with mode 0700; `False` unless it
  is a real directory, owned by this user, closed to group and others. Raises `OSError`.
- `write_all(descriptor: int, data: bytes) -> None`: writes everything, then syncs.
- `sync(descriptor: int) -> None`: `F_FULLFSYNC` where `fcntl` offers it, else `fsync`.
- `sync_directory(path: Path) -> None`

- [ ] **Step 1: Failing tests** `test_creates_a_private_directory`,
  `test_refuses_link_file_and_shared_directory` (each returns `False`),
  `test_write_all_survives_short_writes` (patched `os.write` writing one byte),
  `test_sync_uses_full_sync_when_available`.
- [ ] **Step 2:** Run `pytest tests/unit/test_files.py`. Expected: import error.
- [ ] **Step 3:** Move the ledger's helpers into `files.py` and use them. `write_all` takes the
  sync function from `sync`. The ledger keeps its messages; point the Phase 2 test that
  patches `ledger_module._write_all` at the new name.
- [ ] **Step 4:** Full checks. Expected: all pass.
- [ ] **Step 5:** Commit `refactor: share private file helpers`.

### Task 2: Database, lock and migrations
**Files:** Create `memory/database.py`, `memory/migrations/0001_initial.sql`,
`tests/unit/test_database.py`. Modify `errors.py` (`StateError`),
`tests/privacy/test_boundaries.py`.

**Produces:**
```python
class Database:
    @classmethod
    def open(
        cls, state_root: Path, *, migrate: bool = True, migrations: Path = MIGRATIONS
    ) -> "Database": ...
    def transaction(self) -> AbstractContextManager[None]: ...
    def execute(self, sql: str, parameters: Sequence[object] = ()) -> int: ...  # rows changed
    def query(self, sql: str, parameters: Sequence[object] = ()) -> list[tuple[object, ...]]: ...
    def problems(self) -> tuple[str, ...]: ...
    @property
    def version(self) -> int: ...
    @property
    def pending(self) -> int: ...
    def close(self) -> None: ...


class ConflictError(StateError): ...  # a constraint refused the change
```
- Paths: `<state>/memory/lock`, `<state>/memory/talos.db`, `<state>/memory/content/`.
- Transactions use `BEGIN IMMEDIATE`, are guarded by an `RLock`
  (`check_same_thread=False`) and nest by joining the outer one. An error raised inside a
  nested block rolls back the whole transaction even if caught. `_commit` is its own method so
  tests can fail it. `execute` outside a transaction raises.
- Migrations are `NNNN_name.sql`, applied in order, one transaction each, split with
  `sqlite3.complete_statement`. `schema_migrations(version, checksum, applied_at)` records a
  SHA-256 of the file. An unknown newer version, a changed checksum or a gap raises.
- `open` runs `integrity_check` and `foreign_key_check` and raises on any problem.
  `migrate=False` never creates or changes a database.

Schema (`0001_initial.sql`). Abbreviations for this plan only: `ID` is
`TEXT CHECK (length(x) = 32 AND x NOT GLOB '*[^0-9a-f]*')`, `DIGEST` the same with 64,
`NAME` is `TEXT CHECK (x NOT GLOB '*[^a-z0-9_-]*' AND length(x) BETWEEN 1 AND 64)`,
`NAMES` allows commas too, `TIME` is `TEXT CHECK (length(x) BETWEEN 20 AND 40)`. Write each
check out in the file. `LABEL` is `classification TEXT NULL` limited to the five values
without `secret`, plus `domains NAMES NOT NULL, categories NAMES NOT NULL`. All tables are
`STRICT`.

| Table | Columns and constraints |
|---|---|
| `content` | `digest DIGEST PK`, `size INTEGER >= 0`, `removed_at TIME NULL` |
| `goals` | `goal_id ID PK`, `owner_id NAME`, `domain NAME`, `priority 0..9`, `LABEL`, `text_digest → content`, `created_at TIME` |
| `tasks` | `task_id ID PK`, `goal_id → goals CASCADE`, `role NAME`, `LABEL`, `requirements_digest → content`, `criteria_digest → content`, `state` in the six task states, `attempt_budget 1..10`, `created_at`, `ended_at TIME NULL` |
| `dependencies` | `task_id → tasks CASCADE`, `depends_on → tasks CASCADE`, PK both, `task_id <> depends_on` |
| `grants` | `grant_id NAME PK`, `kind` `standing`/`exact`, `domain`, `category`, `purpose`, `destination_id`, `expires_at`, `content_digest DIGEST NULL` (present exactly when `exact`), `state` `usable`/`spent`/`revoked`, `changed_at` |
| `decisions` | `decision_id INTEGER PK`, `task_id → tasks CASCADE`, `allowed 0/1`, `reason NAME`, `destination_id NAME NULL`, `purpose NAME NULL`, `decided_at` |
| `decision_digests` | `decision_id → decisions CASCADE`, `position`, `digest`, PK first two |
| `decision_grants` | `decision_id → decisions CASCADE`, `grant_id → grants`, `consumed 0/1`, PK first two |
| `executions` | `execution_id ID PK`, `task_id → tasks CASCADE`, `attempt >= 1`, `destination_id`, `decision_id → decisions DEFERRABLE INITIALLY DEFERRED`, `state` `calling`/`finished`/`interrupted`, `status NAME NULL` (present exactly when finished), `dropped_events >= 0`, `started_at`, `ended_at NULL`, `UNIQUE(task_id, attempt)`; unique index on `task_id WHERE state='calling'` |
| `execution_events` | `execution_id → executions CASCADE`, `sequence >= 0`, `kind` of `EventKind`, `output_bytes NULL`, PK first two |
| `artifacts` | `execution_id → executions CASCADE PK`, `digest → content`, `LABEL`, `created_at` |
| `artifact_inputs` | `execution_id → artifacts CASCADE`, `position`, `digest`, PK first two |
| `observations` | `execution_id → executions CASCADE PK`, `destination_id`, `observed_at`, `input_tokens NULL`, `output_tokens NULL`, `retry_after_seconds NULL` |

- [ ] **Step 1: Failing tests** `test_new_database_has_current_version`,
  `test_open_is_private` (directory 0700, files 0600), `test_second_open_is_refused`,
  `test_upgrade_keeps_data`, `test_failed_migration_changes_nothing`,
  `test_newer_version_changed_checksum_and_gap_are_refused`,
  `test_corrupt_database_is_refused_and_left_untouched` (bytes unchanged),
  `test_broken_reference_is_refused`,
  `test_missing_database_beside_leftovers_is_refused` (parametrized: content file, `-wal`),
  `test_existing_empty_file_beside_content_is_refused`,
  `test_check_mode_creates_nothing`, `test_settings` (each pragma),
  `test_nested_failure_rolls_back_everything`, `test_commit_failure_leaves_nothing`,
  `test_errors_carry_no_values` (a synthetic marker in a refused insert is absent from the
  error and its chain), `test_old_sqlite_is_refused`, and one constraint test per `CHECK`
  family and unique index. Boundary rule `sqlite_importers` with a violation self-test.
- [ ] **Step 2:** Run them. Expected: import error.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Full checks. Expected: all pass.
- [ ] **Step 5:** Commit `feat: add the state database and migrations`.

### Task 3: Content files
**Files:** Create `memory/content.py`, `tests/unit/test_content.py`.

**Produces:** `ContentStore(directory: Path)` with `write(content: bytes) -> str`,
`read(digest: str) -> bytes`, `intact(digest: str) -> bool`, `remove(digest: str) -> None`,
`digests() -> tuple[str, ...]`, `remove_unfinished() -> None`.

Writes go to a temporary file (0600, `O_EXCL`, `O_NOFOLLOW`), are synced, renamed to the
digest and followed by a directory sync. Reads refuse links and non-regular files, stop at
1 MiB and verify the digest. Malformed digests are refused before touching a path.

- [ ] **Step 1: Failing tests** `test_write_then_read`, `test_writing_twice_is_harmless`,
  `test_damaged_content_is_replaced_on_write`, `test_missing_altered_linked_or_oversized_is_refused`,
  `test_bad_digest_is_refused` (`"../x"`, `""`, uppercase), `test_failed_write_leaves_no_final_file`,
  `test_remove_unfinished_removes_only_temporaries`.
- [ ] **Step 2:** Expected: import error. **Step 3:** Implement. **Step 4:** Full checks pass.
- [ ] **Step 5:** Commit `feat: store content by digest`.

### Task 4: Goals, tasks and dependencies
**Files:** Create `memory/records.py`, `tests/memory_world.py`, `tests/unit/test_records.py`.

**Consumes:** `Database`, `ContentStore`.
**Produces:**
```python
Identifier = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{32}$")]
class TaskState(StrEnum): PENDING, RUNNING, DRAFT_READY, FAILED, INTERRUPTED, CANCELLED
class Goal(StrictModel): goal_id: Identifier; owner_id: Name; domain: Name
    priority: int (0..9); label: ContentLabel
class Task(StrictModel): task_id: Identifier; goal_id: Identifier; role: Name
    label: ContentLabel; attempt_budget: int (1..10) = 1
    depends_on: tuple[Identifier, ...] = ()
class Unfinished(StrictModel): goal_id: str; task_id: str; state: TaskState
class Records:
    def __init__(self, database: Database, content: ContentStore, clock: Clock) -> None
    def create_goal(self, goal: Goal, text: bytes) -> None
    def create_task(self, task: Task, requirements: bytes, criteria: bytes) -> None
    def cancel_task(self, task_id: str) -> None
    def task_state(self, task_id: str) -> TaskState
    def unfinished(self) -> tuple[Unfinished, ...]   # pending, running, interrupted
```
Repeating a create with identical values changes nothing; different values raise.
Dependencies must already exist in the same goal, so no cycle can be built. `SECRET` labels
are refused before any file is written. Only a `pending` task can be cancelled.

- [ ] **Step 1: Failing tests** `test_create_and_reload_after_reopen`,
  `test_repeated_create_changes_nothing`, `test_conflicting_create_is_refused`,
  `test_secret_is_never_written` (no file, no row), `test_missing_classification_stays_null`,
  `test_unknown_or_foreign_dependency_is_refused`, `test_only_pending_can_be_cancelled`
  (cancel sets `ended_at`), `test_unfinished_lists_ids_and_states`.
- [ ] **Step 2:** Expected: import error. **Step 3:** Implement. **Step 4:** Full checks pass.
- [ ] **Step 5:** Commit `feat: save goals, tasks and dependencies`.

### Task 5: Durable grants
**Files:** Create `memory/grants.py`, `tests/privacy/test_durable_grants.py`. Modify
`sentinel/grants.py`, `sentinel/authorizer.py`, `tests/privacy/test_grants.py`.

**Produces:**
- `sentinel.grants.Grants` (Protocol): property `lock: AbstractContextManager[object]`;
  `add`, `revoke`, `revoke_all() -> int`, `consume`, `usable` with `GrantStore`'s signatures.
  `DisclosureAuthorizer` accepts `Grants`.
- `SqliteGrantStore(database: Database, clock: Clock)`; `lock` is `database.transaction()`.
- Both `Grants` and `DispatchJournal` expose `binding: object | None`. Stores backed by one
  database return that `Database` object; any other store returns `None`.

Revoking a spent grant leaves it spent. `consume` is all or nothing. A row that does not
validate as a grant raises `StateError`. Rows are never deleted.

- [ ] **Step 1: Failing tests.** Run every test in `test_grants.py` against both stores.
  Add `test_revoke_all`, `test_spent_and_revoked_survive_restart`,
  `test_unused_grant_survives_restart`, `test_id_cannot_be_reused_after_restart`,
  `test_consume_is_all_or_nothing`, `test_invalid_row_fails_closed`,
  `test_rolled_back_transaction_keeps_grant_usable`.
- [ ] **Step 2:** Expected: failures for the missing store and `revoke_all`.
- [ ] **Step 3:** Implement. **Step 4:** Full checks pass.
- [ ] **Step 5:** Commit `feat: keep grants across restarts`.

### Task 6: Attempt journal
**Files:** Create `forge/journal.py`, `memory/journal.py`, `tests/unit/test_journal.py`.

**Produces** (`forge/journal.py`):
```python
@dataclass(frozen=True)
class AttemptOutcome:
    status: ProviderStatus
    events: tuple[ProviderEvent, ...] = ()
    dropped_events: int = 0
    usage: Usage | None = None
    retry_after_seconds: int | None = None
    output: ContentItem | None = None


@dataclass(frozen=True)
class Authorization:
    decision: Decision
    execution_id: str | None  # None when denied


class DispatchJournal(Protocol):
    def begin(
        self, task_id: str, destination_id: str, decide: Callable[[], Decision]
    ) -> Authorization: ...
    def finish(self, execution_id: str, outcome: AttemptOutcome) -> None: ...
    def interrupt(self, execution_id: str) -> None: ...
```
`memory.journal.SqliteJournal(database, content, clock)` implements it; its `binding` is
`database`.

`begin`, in one transaction: refuse unless the task is `pending`, under its attempt budget and
its goal and task content is intact; **then** call `decide`; save the decision; if allowed,
add a `calling` execution and set the task `running`. `finish`: refuse `BUSY`, and require
output exactly for `SUCCESS`; write the draft file; then in one transaction save status,
events, artifact with input digests, one observation row, task `draft_ready` or `failed` and
`ended_at`. The same outcome again changes nothing; a different one, or finishing an
interrupted execution, raises. `interrupt` sets execution and task `interrupted`; repeating it
changes nothing.

- [ ] **Step 1: Failing tests** `test_allowed_attempt_is_committed_with_spent_grant` (seen by
  a second connection), `test_denial_saves_only_the_decision`,
  `test_unusable_task_is_refused_before_deciding` (parametrized: unknown, running, ended,
  budget spent, damaged content; `decide` never called),
  `test_failed_commit_keeps_grant_and_saves_nothing`, `test_success_saves_draft_and_provenance`,
  `test_failure_status_fails_the_task`, `test_unknown_usage_stays_null`,
  `test_same_outcome_twice_changes_nothing`, `test_conflicting_outcome_is_refused`,
  `test_second_open_attempt_is_refused`, `test_failed_outcome_save_leaves_calling`,
  `test_interrupt_is_repeatable`.
- [ ] **Step 2:** Expected: import error. **Step 3:** Implement. **Step 4:** Full checks pass.
- [ ] **Step 5:** Commit `feat: record attempts and outcomes`.

### Task 7: The dispatcher records every attempt
**Files:** Modify `forge/dispatcher.py`, `tests/dispatch_world.py`, the contract harness and
the dispatcher tests. Create `tests/privacy/test_dispatch_journal.py`.

**Changes:** `Dispatcher(authorizer, vault, providers, journal: DispatchJournal, clock=...,
capacity=...)`. `DispatchRequest.task_id: str`. `DispatchResult.execution_id: str | None`.
`authorize` runs inside `journal.begin`; a denial raises `DisclosureDeniedError` after the
commit. After the call, or when the deadline passed before it, call `finish`. Any
`BaseException` between `begin` and `finish` calls `interrupt` (a `StateError` from it is
suppressed) and propagates. A `StateError` from `finish` propagates and no draft is returned.
No suspension point is added between the check and the call.

**Owner clarification 1 (shared transaction).** The grant store and the journal must spend and
record in one transaction. `Dispatcher.__init__` raises `ConfigurationError` unless
`authorizer.grants.binding is journal.binding` and neither is `None`.

**Owner clarification 2 (outcome save).** `interrupt` is called only for a failure *before*
`finish` is entered (the provider call, cancellation, the deadline). If `finish` itself fails,
the dispatcher does not call `interrupt` and does not try again: the error propagates, no draft
is returned, the grant stays spent and the execution stays `calling` for restart
reconciliation.

`tests/dispatch_world.py` builds real memory in the layout's state root, creates a fresh
synthetic pending task per request and closes the database after each test.

- [ ] **Step 1: Failing tests** `test_record_is_committed_before_the_call` (the fake reads a
  second connection), `test_no_call_when_the_commit_fails`,
  `test_busy_records_nothing`, `test_unwired_destination_records_nothing`,
  `test_invalid_request_records_nothing`, `test_late_deadline_finishes_as_timeout`,
  `test_cancellation_is_saved_as_interrupted`, `test_unsaved_outcome_returns_no_draft`,
  `test_second_dispatch_of_a_task_is_refused`, `test_mismatched_wiring_is_refused`
  (in-memory grants with a database journal; two databases; each refused at construction),
  `test_failed_finish_leaves_calling_and_spent` (dispatcher with a `finish` that raises: error
  propagates, no draft, `interrupt` not called, execution `calling`, grant spent).
- [ ] **Step 2:** Expected: failures on the new arguments.
- [ ] **Step 3:** Implement; update existing wiring without weakening any assertion.
- [ ] **Step 4:** Full checks pass.
- [ ] **Step 5:** Commit `feat: record every dispatch`.

### Task 8: Restart and reconciliation
**Files:** Create `memory/recovery.py`, `tests/fakes/crasher.py`,
`tests/privacy/test_restart.py`.

**Produces:**
```python
@dataclass(frozen=True)
class Memory:
    database: Database; content: ContentStore; records: Records
    grants: SqliteGrantStore; journal: SqliteJournal
    def close(self) -> None: ...
def open_memory(state_root: Path, clock: Clock = utc_now) -> Memory: ...
def reconcile(database: Database, clock: Clock) -> int:  # attempts marked interrupted
def damaged_content(database: Database, content: ContentStore) -> tuple[str, ...]
```
`open_memory` opens the database, removes temporary files and files without a present row,
then reconciles in one transaction. Damaged content is reported, never deleted.

`crasher.py` takes a state root and a point (`before-begin-commit`, `after-begin-commit`,
`in-provider`, `after-draft-file`, `after-finish-commit`) and leaves with `os._exit`.

- [ ] **Step 1: Failing tests** `test_state_after_a_crash` (parametrized over the five points:
  execution, task and grant state, calls made, orphan files), `test_reconcile_twice`,
  `test_nothing_is_called_or_marked_successful_on_restart`,
  `test_damaged_content_is_reported_and_blocks_the_task`,
  `test_no_marker_text_in_database_files` (markers in goal text, requirements, instruction,
  context, draft and provider error message; searched in `talos.db`, `-wal`, `-shm`).
- [ ] **Step 2:** Expected: import error. **Step 3:** Implement. **Step 4:** Full checks pass.
- [ ] **Step 5:** Commit `feat: reconcile unfinished work after a restart`.

### Task 9: Retention
**Files:** Create `memory/retention.py`, `tests/privacy/test_retention.py`.

**Produces:** `PurgeReport(content_removed: int, goals_removed: int)` and
`purge(database, content, now: datetime, content_age=timedelta(days=30),
history_age=timedelta(days=180)) -> PurgeReport`.

A goal ends at the latest `ended_at` of its tasks, only if every task is in an ended state
(P3). A goal without tasks has not ended. Expired means `now - ended >= age`. Content is
marked removed in a transaction, then its file deleted; a file is kept while any unexpired
goal refers to its digest. Then expired goals are deleted, cascading, followed by
unreferenced content rows. Grant rows are never touched.

- [ ] **Step 1: Failing tests** `test_boundaries` (one second either side of both ages),
  `test_unfinished_goals_are_kept` (pending, running, interrupted, no tasks),
  `test_shared_content_stays`, `test_grants_are_kept`, `test_purge_twice`,
  `test_goal_with_attempts_is_deleted_completely` (no row refers to it afterwards),
  `test_interrupted_purge_completes_later` (fail after marking, rerun),
  `test_purged_content_is_not_damaged`, `test_naive_time_is_refused`.
- [ ] **Step 2:** Expected: import error. **Step 3:** Implement. **Step 4:** Full checks pass.
- [ ] **Step 5:** Commit `feat: purge expired content and history`.

### Task 10: Owner commands
**Files:** Modify `__main__.py`. Create `tests/unit/test_state_command.py`.

`state check`, `state list`, `state purge`, `grants revoke-all`, each with `--config`. `check`
opens with `migrate=False` and changes nothing; it prints the schema version, pending
migrations, problems and damaged content digests, exiting 1 on any problem or damage. The
others use `open_memory`, so they reconcile first. Output holds ids, states, counts and
digests only.

- [ ] **Step 1: Failing tests** `test_check_on_new_healthy_and_damaged_state`,
  `test_check_changes_nothing`, `test_list_shows_interrupted`, `test_purge_reports_counts`,
  `test_revoke_all_leaves_no_usable_grant`, `test_commands_refuse_while_state_is_held`,
  `test_output_has_no_content`.
- [ ] **Step 2:** Expected: unknown command. **Step 3:** Implement. **Step 4:** Full checks pass.
- [ ] **Step 5:** Commit `feat: add state and grant commands`.

### Task 11: Documents and verification
**Files:** `README.md`, `docs/{ARCHITECTURE,SAFETY,THREAT_MODEL,GETTING_STARTED,DECISIONS,PROGRESS}.md`.

- [ ] **Step 1:** ARCHITECTURE: tables and status as built. THREAT_MODEL: the design's added
  risks and every limitation found. GETTING_STARTED: the owner commands. DECISIONS:
  implementation choices, awaiting review. SAFETY changes only if a rule is affected, and then
  only after asking the owner.
- [ ] **Step 2:** Break each of these on purpose, one at a time in a scratch copy, and confirm a
  test fails: commit before call; grant state change in `consume`; refusal of reused ids;
  reconciliation; interrupted on cancel; outcome comparison; digest check on read; refusal to
  recreate; shared-content retention; `SECRET` refusal.
- [ ] **Step 3:** In a fresh clone with an empty cache: `uv sync --locked`, tests on Python 3.12
  and 3.14, ruff, format, mypy. Run the restart tests 20 times.
- [ ] **Step 4:** Record actual results and deferred issues in PROGRESS. Commit
  `docs: record Phase 3 results`.
