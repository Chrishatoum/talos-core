# Phase 6 Owner Approval and Draft Workspace Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Through the local CLI the owner sees the exact draft and what changed, approves or rejects that exact version, edits drafts in a private per-goal workspace (with Git checkpoints where authorized) and imports edits as new owner versions, and approves each disclosure after seeing exactly what would be sent.

**Architecture:**
- **Owner versions are attempts of origin `owner`** (migration 0005 rebuilds `executions`), so Phase 5's version binding, invalidation and lineage apply unchanged.
- **`memory/approvals.py` owns the SQL** for review requests, disclosure requests, owner versions and workspace records. Supersession is a module function every store calls inside its own transaction.
- **`gate/` holds the owner side:** pure rules (`requests.py`), terminal-safe display (`display.py`), the workspace and its `git` runner (`workspace.py`), and `GateService` (`service.py`), which the CLI calls and Phase 7 will reuse.
- **Sentinel gains `required_grants`,** sharing the authorizer's matching rules, so a disclosure presentation shows exactly what approval would issue.

**Tech Stack:** Python 3.12+ standard library (`difflib`, `subprocess`), Pydantic, pytest. The system `git` binary for checkpoints (owner decision 5). No new Python dependencies.

**Spec:** [phase-6-gate.md](phase-6-gate.md) (owner requirements R1 to R6, refinements F1 to F5, decisions D-051 to D-058). SAFETY.md is normative.

**Owner approval, 2026-12-13:** design and all 11 tasks approved with five refinements, each with a regression test:
- **F1** (Task 8): review tasks are not downstream work; editing after a completed independent review succeeds.
- **F2** (Tasks 4 and 6): approving over a failed, inconclusive or incomplete review needs `--override-review`, records the override permanently and never reads verified.
- **F3** (Task 10): pending workspace cleanup is persisted and retried on restart.
- **F4** (Tasks 7 and 8): checkpoints commit the stored bytes through Git plumbing; a failed checkpoint is retried without a new version.
- **F5** (Task 9): approval fails once the proposed grants' expiry has passed.

## Global Constraints
- **Data and workers:** trusted plans, synthetic data and fake workers only. No provider, credential or personal data. No command starts the scheduler (D-033). No external action of any kind.
- **Owner:** `Config.owner_id` is required by every gate command; a decision needs `goals.owner_id == owner_id` and records `decided_by`.
- **Waiting for the owner:** acceptance `awaiting_owner`, `review_failed`, `review_inconclusive` or `review_incomplete`.
- **Requests:** presentations expire after 24 hours. One open review request per task. The confirmation code is the first 12 hex characters of the version digest (draft) or presentation digest (disclosure). A request is decided at most once.
- **Grants:** expiry default 24 hours, at most 720. Approval inserts exactly the presented grants and clears the task's `awaiting_approval` wait.
- **Owner versions:** origin `owner`, destination and vendor `owner` (reserved), no decision, never counted against the budget, label inherited (may be raised, never lowered), 1 to 1 MiB of bytes. They always end waiting for the owner and never start an automatic revision.
- **Separation:** draft commands never read or write grants; disclosure commands never change acceptance.
- **Workspace:** `<state>/workspace/<goal_id>/<task_id>.md` (`.json` for JSON checks). Files are written only by owner commands. Git only for authorized goals; no remote, hooks, filters, includes or `.gitattributes`; commit messages hold ids, version number, author and digest prefix only; committer `TALOS <talos@localhost>`.
- **Display:** C0 controls except `\n` and `\t`, C1 controls, DEL and non-UTF-8 bytes print as `\xNN`.
- **Privacy and boundaries:** rows hold ids, closed values, digests, counts and times only. Errors use fixed messages raised `from None`. Only `memory/database.py` imports `sqlite3`. `sentinel`, `forge` and `council` import nothing from `gate`. Only `gate/workspace.py` runs `git`.
- **Commands:** run from the repository root with `uv run --offline --locked`. Each task ends with `pytest`, `ruff check .`, `ruff format --check .` and `mypy` passing.
- **Commits:** local on `phase-6` with no assistant attribution. No push or merge. `docs/design/web-dashboard.md` is never staged.
- **Platforms:** macOS is tested. Ubuntu is unverified.

## Review Focus
- **The owner edits the workspace file while a revision is running.** Import is refused (the task is not `draft_ready`); the file is untouched and a later checkout refuses to overwrite it without `--discard-edits` (Task 8).
- **A presented request is approved after the scheduler produced a new version** in between (for example a pending revision finished). The approval fails as stale and changes nothing (Task 4).
- **The owner hand-adds a remote, a hook or a filter to a goal's repository.** TALOS refuses to commit and never runs the hook (Task 7).
- **A draft contains terminal escape sequences or invalid UTF-8.** `draft show`, `draft diff` and `disclosure show` print them neutralized; `--output` writes the exact bytes (Task 6).
- **A disclosure is approved after the request it would send changed** (a new input draft or revision). The approval fails as stale and issues no grant (Task 9).

---

### Task 1: Migration 0005 and the owner identity
**Files:**
- Create: `memory/migrations/0005_gate.sql`, `tests/unit/test_migration_0005.py`.
- Modify: `config.py` (`owner_id: Name`), `sentinel/registry.py` (refuse destination or vendor `owner`), `tests/unit/test_database.py` and `test_state_command.py` (version 5), test config fixtures.

**Produces:**
- `executions` rebuilt (first line `-- talos: foreign-keys-off`): `origin TEXT NOT NULL DEFAULT 'provider' CHECK (origin IN ('provider','owner'))`, `decision_id` nullable, `CHECK ((origin = 'owner') = (decision_id IS NULL))`, `CHECK (origin = 'provider' OR (destination_id = 'owner' AND vendor = 'owner' AND state = 'finished' AND status = 'success'))`. The `one_open_execution_per_task` index is recreated.
- `review_requests(request_id PK, task_id → tasks, execution_id → executions, digest, presented_at, expires_at, state IN ('open','approved','rejected','expired','superseded'), decided_at, decided_by, override_reason IN (NULL,'review_failed','review_inconclusive','review_incomplete'))`, with `CHECK (override_reason IS NULL OR state = 'approved')` and `CHECK ((state IN ('approved','rejected')) = (decided_by IS NOT NULL))` and a partial unique index on `task_id WHERE state = 'open'`.
- `disclosure_requests(request_id PK, task_id, destination_id, purpose, presentation_digest, grant_expires_at, presented_at, expires_at, state, decided_at, decided_by)`; `disclosure_request_items(request_id, position, digest, classification, domains, categories, needs IN ('none','standing','exact'), PK(request_id, position))`; `disclosure_grants(request_id, grant_id → grants, PK(request_id, grant_id))`.
- `workspace_goals(goal_id PK → goals, checkpoints 0/1, changed_at, changed_by)`; `workspace_checkouts(task_id PK → tasks, execution_id, digest, written_digest, checked_out_at)`; `workspace_commits(execution_id PK → executions, goal_id, commit_id CHECK 40 hex, committed_at)`; `workspace_cleanups(goal_id PK, requested_at)` with no foreign key.

- [ ] **Step 1: Failing tests:** `test_migration_0005_keeps_every_execution_and_reference` (a version-4 database with executions, artifacts, sources and verifications migrates with identical rows and `origin = 'provider'`); `test_owner_execution_checks` (an owner row with a decision, or a provider row without one, raises `ConflictError`); `test_one_open_review_request_per_task`; `test_decided_request_needs_decided_by`; `test_config_without_owner_id_is_refused`; `test_registry_refuses_reserved_owner_destination`.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement** the migration, `owner_id` and the reserved name.
- [ ] **Step 4: Run the full suite.** Expected: PASS.
- [ ] **Step 5: Commit.** `feat: migration 0005 and the owner identity`.

### Task 2: Owner versions in the journal and the review step
**Files:**
- Modify: `memory/journal.py` (budget counts `origin = 'provider'` only), `memory/scheduling.py` (`last_destination` ignores owner rows), `memory/verification.py` (`Draft.origin`; `await_owner`), `council/decisions.py`, `nexus/review.py`.
- Test: `tests/unit/test_owner_versions.py`, `tests/unit/test_decisions.py`.

**Interfaces:**
- Produces: `Draft.origin: Literal["provider", "owner"]`; `after_checks(level, passed, round_, budget, *, owner_version: bool = False) -> Next` and `after_reply(level, outcome, round_, budget, *, owner_version: bool = False) -> Next`, where an owner version maps `REVISE` to `REVIEW_FAILED` and `ACCEPT` to `AWAIT_OWNER`; `VerificationStore.await_owner(draft: Draft, checks: Literal["passed", "skipped"]) -> None` (one transaction: verification row, acceptance `awaiting_owner`).
- Test helper in `tests/scheduling_world.py`: `owner_version(world, task_id, data: bytes) -> str` inserting an owner attempt directly (Task 8 replaces it with the real import).

- [ ] **Step 1: Failing tests:** `test_owner_version_at_level_none_waits_for_owner`; `test_owner_version_failing_checks_ends_review_failed_without_revision`; `test_owner_version_failing_verdict_ends_review_failed_without_revision`; `test_owner_version_passing_review_waits_for_owner`; `test_owner_attempt_does_not_use_the_budget` (budget 1, one provider attempt, one owner attempt, an owner retry still dispatches); `test_owner_version_lineage_keeps_the_writer_vendor` (contributors of the owner version include the base writer's vendor and `owner`); `test_last_destination_ignores_owner_versions`; decision-table rows for `owner_version=True`.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run the full suite.** Expected: PASS.
- [ ] **Step 5: Commit.** `feat: owner versions wait for the owner and never revise automatically`.

### Task 3: Request rules and display
**Files:**
- Create: `gate/requests.py`, `gate/display.py`, `tests/unit/test_gate_rules.py`, `tests/unit/test_display.py`.

**Produces:**
- `gate/requests.py`: `WAITING_FOR_OWNER: frozenset[str]`; `REQUEST_TTL = timedelta(hours=24)`; `DEFAULT_GRANT_HOURS = 24`; `MAX_GRANT_HOURS = 720`; `confirmation_code(digest: str) -> str` (first 12 characters); `code_matches(digest: str, code: str) -> bool` (exact, lower-case hex, constant-time compare).
- `gate/display.py`: `sanitize(data: bytes) -> str`; `version_diff(old: bytes | None, new: bytes, old_name: str, new_name: str) -> str` (sanitized `difflib.unified_diff`, empty old for v1).

- [ ] **Step 1: Failing tests:** `test_sanitize_neutralizes_controls_and_invalid_utf8` (`b"a\x1b[31mb\x07\x9b\xffc\n\t"` → `"a\\x1b[31mb\\x07\\x9b\\xffc\n\t"`, and `"\u009b"` encoded as UTF-8 also escaped); `test_diff_marks_changes_and_is_sanitized`; `test_code_is_twelve_hex_and_matching_is_exact` (upper case, 11 or 13 characters refused); `test_gate_rules_import_nothing_from_memory` (boundary).
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run.** Expected: PASS.
- [ ] **Step 5: Commit.** `feat: gate request rules and terminal-safe display`.

### Task 4: Review requests: present, approve, reject, supersede
**Files:**
- Create: `memory/approvals.py`, `tests/unit/test_review_requests_gate.py`.
- Modify: `memory/verification.py` (`_start_revision` supersedes), `memory/scheduling.py` (cancel, abandon supersede).

**Interfaces:**
- Produces:
  - `ReviewRequest(StrictModel)`: `request_id`, `task_id`, `execution_id`, `digest`, `code`, `presented_at`, `expires_at`, `state`.
  - `ApprovalStore(database, content, clock)`: `present(task_id: str) -> ReviewRequest` (returns the open request, or opens one for the current version; `ConflictError` unless the task waits for the owner); `approve(request_id: str, code: str, owner_id: str, *, override_review: bool = False) -> None` (an override is required exactly when the acceptance is `review_failed`, `review_inconclusive` or `review_incomplete`, and stores `override_reason`); `reject(request_id: str, code: str, owner_id: str) -> None`; `owner_decision(task_id: str) -> Literal["approved", "rejected"] | None` (for the current version).
  - Module function `supersede_requests(database: Database, task_id: str, now: str) -> None`, called inside the caller's transaction.
- Approve checks, all in one transaction: open; `now < expires_at` (else mark `expired`, commit that, raise `ConflictError`); code matches; version is current and intact; acceptance in `WAITING_FOR_OWNER`; owner matches. Then acceptance `accepted`, request `approved`.

- [ ] **Step 1: Failing tests:** `test_approve_accepts_the_presented_version_once` (second approve raises, nothing changes); `test_wrong_code_and_wrong_owner_change_nothing`; `test_expired_request_fails_and_is_marked_expired`; `test_new_version_supersedes_the_open_request` (an owner revision after presentation: approve raises); `test_cancel_and_abandon_supersede`; `test_reject_keeps_waiting_and_allows_later_approval` (reject, present again, approve); `test_presenting_twice_returns_the_same_open_request`; `test_approval_survives_reopening_the_database` (present, close, reopen, approve); `test_approval_releases_dependents_next_cycle` (scheduler world: a dependent waits `dependency_unverified`, approve, one cycle, the dependent runs); `test_waiting_for_approval_holds_no_slot` (capacity 1: an approval wait and an independent task; the independent task runs); `test_draft_approval_issues_no_grant` (grant count unchanged); `test_override_is_required_and_recorded` (F2: `review_failed` without the flag raises and changes nothing; with it, `override_reason = 'review_failed'` stays on the request; the flag on an `awaiting_owner` draft raises); `test_rejected_request_can_never_be_approved` (approving the rejected request id raises; only a fresh request works).
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run the full suite.** Expected: PASS.
- [ ] **Step 5: Commit.** `feat: durable review requests bound to the presented version`.

### Task 5: Owner decisions in statuses and retry
**Files:**
- Modify: `memory/scheduling.py` (`TaskFacts.owner_version: bool`, `owner_decision`, `verified: bool`), `nexus/status.py`, `nexus/review.py` (`retry_task` handles a rejected draft), `memory/verification.py` (`owner_revision` accepts `awaiting_owner` when the current version was rejected).
- Test: `tests/unit/test_review_status.py`, `tests/unit/test_gate_retry.py`.

**Produces:** the statuses "Verified · approved by you", "Approved by you · review overridden", "Approved by you · not verified", "Rejected by you: your decision", "Your edit · checking", "Your edit · under review", "Your edit · awaiting your approval".

- [ ] **Step 1: Failing tests:** one parametrized `test_owner_decision_statuses` row per status above; `test_retry_after_rejection_starts_one_owner_revision` (revision row `started_by = 'owner'`, round unchanged, previous draft is the rejected version, no corrections source).
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run the full suite.** Expected: PASS.
- [ ] **Step 5: Commit.** `feat: owner decision statuses and retry after rejection`.

### Task 6: Gate service: show, diff, inbox
**Files:**
- Create: `gate/service.py`, `tests/unit/test_gate_service.py`.
- Modify: `__main__.py` (`draft show|diff`, `review inbox`), `tests/unit/test_task_commands.py`.

**Interfaces:**
- Produces: `GateService(memory: Memory, clock: Clock, owner_id: str, workspace: Workspace | None = None)` with `show(task_id: str, version: int | None = None) -> str` (header, diff from the previous version, sanitized draft; presents a request only for the current version of a waiting task), `write_exact(task_id: str, version: int | None, target: Path) -> None` (refuses an existing target), `diff(task_id: str, from_: int | None, to: int | None) -> str`, `inbox() -> tuple[InboxEntry, ...]`.
- `InboxEntry(StrictModel)`: `goal_id`, `task_id`, `status`, `request_id: str | None`, `expires_at: datetime | None`, `kind: Literal["draft", "disclosure"]`.

- [ ] **Step 1: Failing tests:** `test_show_names_the_review_outcome_and_the_override_flag` (F2: a `review_failed` draft's presentation says the review failed and that approving needs `--override-review`; never "Verified"); `test_show_prints_header_diff_and_sanitized_draft` (the code and expiry in local time appear; an escape sequence appears as `\x1b`); `test_show_older_version_opens_no_request`; `test_write_exact_writes_bytes_and_never_overwrites`; `test_inbox_lists_ids_and_statuses_only` (no draft text in the output); `test_cli_draft_show_and_approve` (CLI: show, then `draft approve <id> <code>` prints `approved`); `test_gate_commands_refuse_without_owner_id`.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.** The CLI also gets `draft approve <request> <code> [--override-review]` and `draft reject <request> <code>`.
- [ ] **Step 4: Run the full suite.** Expected: PASS.
- [ ] **Step 5: Commit.** `feat: draft show, diff, inbox and approval commands`.

### Task 7: Workspace and Git checkpoints
**Files:**
- Create: `gate/workspace.py`, `tests/unit/test_workspace.py`, `tests/privacy/test_workspace_git.py`.
- Modify: `memory/approvals.py` (workspace records), `gate/service.py` (`checkout`, `authorize`, `revoke`), `__main__.py` (`draft checkout`, `workspace authorize|revoke`).

**Interfaces:**
- Produces:
  - `find_git() -> Path | None`; `GitRunner(executable: Path, timeout: float = 20.0)` with `init(directory: Path) -> None`, `require_safe(directory: Path) -> None` (`WorkspaceError` on any remote, `include`, `includeIf`, `filter.*`, `diff.*` key or a `.gitattributes` file), `commit_bytes(directory: Path, name: str, data: bytes, message: str) -> str` (F4: plumbing with a temporary index and a compare-and-swap `update-ref`; never touches the working tree or the owner's index; returns the commit id).
  - `GateService.sync(goal_id: str) -> int`: commits every pending version of an authorized goal, in attempt order, from the content store (F4); `talos workspace sync <goal>`.
  - `Workspace(root: Path, git: GitRunner | None)` with `goal_dir(goal_id: str) -> Path` and `draft_path(goal_id: str, task_id: str, json: bool) -> Path`, both refusing symlinked components and anything outside `root`.
  - `GateService.checkout(task_id: str, *, discard_edits: bool = False) -> Path`; `authorize(goal_id: str) -> None`; `revoke(goal_id: str) -> None`.
  - `WorkspaceError(TalosError)` in `errors.py`.
- The runner's environment is exactly the one in the spec (`PATH`, `LC_ALL=C`, `GIT_CONFIG_NOSYSTEM=1`, `GIT_CONFIG_GLOBAL=/dev/null`, `GIT_TERMINAL_PROMPT=0`, `HOME` = an empty directory under the workspace) with `-c core.hooksPath=/dev/null -c commit.gpgsign=false -c core.fsmonitor=false -c protocol.allow=never` and `--no-pager`.

- [ ] **Step 1: Failing tests:** `test_unauthorized_goal_gets_files_but_no_git`; `test_checkout_commits_every_version_in_order` (three versions → three commits, `git log` messages hold ids, `vN`, author and digest prefix only); `test_checkout_refuses_to_overwrite_edits` and `--discard-edits` overwrites; `test_only_the_written_file_is_committed` (another changed file stays uncommitted); `test_refuses_remote_filter_include_and_gitattributes` (one parametrized case each; nothing committed); `test_hooks_never_run` (a `pre-commit` hook that writes a marker file in `.git/hooks`; no marker after checkout); `test_symlinked_goal_directory_is_refused`; `test_no_git_still_writes_files` (`git=None`); `test_commit_messages_and_rows_hold_no_draft_text`; `test_commit_never_touches_the_working_file_or_index` (F4: a modified working file and a staged unrelated file are unchanged after a commit, and the commit holds the stored bytes); `test_failed_checkpoint_is_retried_by_sync_without_a_new_version` (F4: `update-ref` made to fail once; the version stays pending; `sync` commits it; execution count unchanged). Skip the Git tests with a reason if `find_git()` is `None`.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run the full suite.** Expected: PASS.
- [ ] **Step 5: Commit.** `feat: private per-goal workspace with authorized Git checkpoints`.

### Task 8: Importing owner edits
**Files:**
- Modify: `memory/approvals.py` (`record_owner_version`), `gate/service.py` (`import_draft`), `__main__.py` (`draft import [--classification]`), `tests/scheduling_world.py` (`owner_version` helper now uses the store).
- Test: `tests/unit/test_draft_import.py`.

**Interfaces:**
- Produces: `ApprovalStore.record_owner_version(task_id: str, base_execution: str, data: bytes, label: ContentLabel) -> str` (one transaction: content, owner attempt with the next attempt number, artifact, `previous_draft` source, invalidate verifications, `supersede_requests`, cancel the open review task of the old version, acceptance `drafting`); `GateService.import_draft(task_id: str, classification: Classification | None = None) -> str`.

- [ ] **Step 1: Failing tests:** `test_import_creates_an_owner_version_and_never_approves` (status "Your edit · checking", then after the step at level `none`: "Your edit · awaiting your approval"); `test_import_invalidates_verification_and_supersedes_requests`; `test_import_cancels_the_old_review_task` (pending: cancelled; running: cancel requested and its reply settles `stale`); `test_import_refuses_stale_base`; `test_import_refuses_after_a_downstream_work_task_started`; `test_edit_after_a_completed_independent_review_succeeds` (F1: the review task is `draft_ready`, no work dependent started, import succeeds); `test_checkpoint_holds_the_stored_bytes_when_the_file_changes_during_import` (F4: the content store write is wrapped to rewrite the workspace file right after the read; the committed blob equals the recorded digest's bytes and the file keeps the editor's bytes as unsaved work); `test_import_refuses_unchanged_empty_and_oversized_files`; `test_import_refuses_while_a_revision_runs`; `test_classification_may_rise_never_fall`; `test_original_version_stays_readable_and_committed` (authorized goal: Git log holds both versions); `test_edit_then_approve_separately` (import, review step, present, approve: status "Approved by you · not verified" at level `checks`).
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run the full suite.** Expected: PASS.
- [ ] **Step 5: Commit.** `feat: import owner edits as new versions`.

### Task 9: Disclosure approval
**Files:**
- Create: `sentinel/required.py`, `tests/unit/test_required_grants.py`, `tests/unit/test_disclosure_requests.py`.
- Modify: `memory/approvals.py` (disclosure requests), `gate/service.py` (`show_disclosure`, `approve_disclosure`, `reject_disclosure`), `__main__.py` (`disclosure show [--grant-hours] | approve | reject`).

**Interfaces:**
- Produces:
  - `required_grants(request: DisclosureRequest, grants: Sequence[DisclosureGrant], now: datetime, expires_at: datetime, id_prefix: str) -> tuple[DisclosureGrant, ...]`: the minimal standing grants (per missing domain and category pair, INTERNAL) and exact grants (per CONFIDENTIAL item occurrence) that would make the authorizer allow the request. Refuses with `PolicyError` when no grant can (RESTRICTED or secret to cloud, local-only).
  - `GateService.show_disclosure(task_id: str, grant_hours: int = 24) -> str`; `approve_disclosure(request_id: str, code: str) -> tuple[str, ...]` (grant ids); `reject_disclosure(request_id: str, code: str) -> None`.
- The presentation digest is SHA-256 over canonical JSON of destination, purpose, the item digests and labels in order, the proposed grants and their expiry.

- [ ] **Step 1: Failing tests:** `test_required_grants_make_the_authorizer_allow` (property over synthetic requests: after adding the returned grants, `authorize` allows; with any one removed, it denies); `test_show_lists_destination_purpose_items_and_grants` (standing grants are described as reusable until a local time); `test_approve_issues_exactly_the_presented_grants_and_clears_the_wait` (next cycle dispatches; grant count up by exactly the presented number); `test_changed_request_is_stale` (a new input draft after presentation: approve raises, no grant); `test_replay_expired_and_wrong_owner_fail`; `test_draft_and_disclosure_codes_are_not_interchangeable`; `test_disclosure_approval_never_changes_acceptance`; `test_grant_hours_bounds` (0 and 721 refused); `test_expired_proposed_grant_fails_inside_a_valid_presentation` (F5: `--grant-hours 1`, clock +2 hours, approve raises, no grant, request still open until its own expiry); `test_restricted_task_offers_no_cloud_grant`.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run the full suite.** Expected: PASS.
- [ ] **Step 5: Commit.** `feat: disclosure approval shows exactly what would be sent`.

### Task 10: Retention and deletion
**Files:**
- Modify: `memory/retention.py` (a goal waiting for the owner, or with an open request, has not ended; the purge transaction inserts `workspace_cleanups` rows for purged goals), `memory/recovery.py` (`open_memory` runs pending cleanups first), `gate/workspace.py` (`remove_goal_dir(goal_id) -> None`, idempotent, never following links), `gate/service.py` (`delete_workspace`), `__main__.py` (`workspace delete <goal> --confirm <goal>`).
- Boundary: `memory` must not import `gate`; `open_memory` takes the cleanup as an injected callable `cleanup: Callable[[str], None] | None` that the CLI supplies from `gate.workspace`.
- Test: `tests/privacy/test_retention.py`, `tests/unit/test_workspace.py`.

- [ ] **Step 1: Failing tests:** `test_goal_waiting_for_owner_is_never_purged`; `test_purge_deletes_the_goal_workspace_and_history`; `test_workspace_delete_needs_matching_confirmation`; `test_workspace_delete_refuses_paths_outside_the_root`; `test_crash_between_purge_and_removal_is_cleaned_on_restart` (F3: a real process exits after the purge commit and before removal; the directory and its `.git` remain; the next `open_memory` removes them and clears the row).
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run the full suite.** Expected: PASS.
- [ ] **Step 5: Commit.** `feat: retention and deletion cover the draft workspace`.

### Task 11: Privacy, restart and records
**Files:**
- Create: `tests/privacy/test_gate_privacy.py`, `tests/privacy/test_gate_restart.py`.
- Modify: `tests/privacy/test_boundaries.py`, `docs/PROGRESS.md`, `docs/DECISIONS.md` (D-051 onward from the owner's approval; implementation choices I-063 onward from the ledger), `docs/ARCHITECTURE.md` (`review_approvals` arrives as `review_requests`; the workspace), `docs/GETTING_STARTED.md` (the new commands).

- [ ] **Step 1: Failing tests:** `test_no_draft_text_in_rows_logs_or_commits` (markers in drafts, owner edits and disclosed items: full database dump, captured logs and `git log -p` messages hold none; the workspace files do); `test_boundaries_for_gate` (`sentinel`, `forge`, `council` import nothing from `gate`; only `gate/workspace.py` imports `subprocess` within `gate`); `test_crash_during_approval_leaves_it_undecided_or_whole` (crash before and after the approval commit, 10 runs each: the request is open with the task waiting, or approved with the task accepted, never half); `test_crash_during_import_leaves_no_half_version`.
- [ ] **Step 2: Run.** Expected: the restart tests FAIL until a crasher mode exists.
- [ ] **Step 3: Implement** the crasher modes and update the records.
- [ ] **Step 4: Verify.** Full suite; restart tests 20 times; a fresh clone into an empty `UV_CACHE_DIR` on Python 3.12 and 3.14; deliberate breakage checks (code check, expiry check, supersession, the owner-version `AWAIT_OWNER` mapping, the grant set comparison, the remote check, the hooks override, sanitization), each failing a test.
- [ ] **Step 5: Commit.** `docs: Phase 6 progress and records`.

---

## Execution
- **Method:** the owner's established method: inline execution of all 11 tasks, then one fresh reviewer on the most capable model for the whole branch.
- **After the review:** fix Critical and Important findings test-first, then report the hash and the test results.
- **Hold:** no merge or push without sign-off.
