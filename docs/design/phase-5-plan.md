# Phase 5 Independent Review Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A writer task's draft is checked as deeply as the owner's plan says: not at all, by structure checks, or by a review task run by a vendor that contributed nothing to the draft. A recorded failure sends it back for at most two automatic revisions. Dependents start only on an accepted draft.

**Architecture:**
- **`council/` holds pure logic:**
  - review levels;
  - criterion ids;
  - structure checks;
  - verdict parsing;
  - the decision table that maps a check or verdict to the next step.
- **`memory/verification.py` owns the SQL:**
  - verifications, replies and revisions;
  - review task creation;
  - the lineage query.
- **The journal records each attempt's vendor and exact sources** in its existing `begin` transaction.
- **`nexus/review.py` is one idempotent step** that the scheduler runs at the start of every cycle. Unique constraints make repeats and restarts harmless.

**Tech Stack:** Python 3.12+ standard library, Pydantic, pytest. No new dependencies.

**Spec:** [phase-5-review.md](phase-5-review.md) (D-039 to D-043, D-045 to D-050). SAFETY.md is normative.

**Owner approval, 2026-12-12:** all 11 tasks approved, with two requirements made explicit (D-049, D-050):
- **Atomic verdict handling:** recording a reply or check result and applying its state change (acceptance, revision, owner wait) is one store call and one transaction.
- **Complete disclosure history:** review attempts record a `reviewed_draft` source for the exact draft and an `input` source for each writer input they receive.

## Global Constraints
- **Data and workers:**
  - Trusted plans, synthetic data and fake workers only.
  - No provider, credential or personal data.
  - No command starts the scheduler (D-033).
- **Review levels:**
  - The default level is `none` (D-043).
  - A task's own level wins over the goal's. `consequential` raises the level to `independent_and_owner`.
  - Only the stored plan sets a level. No reply, draft or correction can change it.
- **Accepted means:**
  - `none`: at once.
  - `checks`: the checks pass.
  - `independent`: the checks pass and a valid `pass` covers every criterion.
  - `independent_and_owner`: never in Phase 5; a passing review shows "Verified · awaiting your approval" and dependents wait (D-047).
- **Revisions:**
  - Only a failed structure check or a valid `fail` verdict starts an automatic revision.
  - At most 2 automatic rounds per task, enforced by a CHECK.
  - At most one revision per verification, enforced by a primary key.
  - Timeout, interruption, provider failure, cancellation, malformed reply, damaged draft and contributor verdicts all end `review_incomplete`, with no round spent (D-048).
- **Independence:**
  - The reviewer's vendor must not be in the draft's contributors.
  - Contributors are computed from recorded attempt sources, by attempt id, never by bytes (D-045).
  - Unknown lineage (`executions.vendor IS NULL`) means no eligible reviewer.
- **Verdict format:**
  - Ids are `c1..cN` in plan order.
  - The reply must give exactly one result per id. A missing, duplicate or unknown id, an extra key, a duplicate JSON key, or invalid JSON or UTF-8 is `malformed`.
  - A `pass` with any `fail` or `unclear` result counts as `fail`.
- **Size limits:**
  - At most 50 criteria per task, and corrections of at most 64 KiB.
  - A task at level `checks` or above takes at most 28 inputs. A review or a revision dispatch adds two items, and 32 items is the dispatch limit.
- **Privacy and boundaries:**
  - Corrections, criteria, check specs and replies are content files. Rows hold ids, closed values, digests, counts and times only.
  - Errors use fixed messages raised `from None`.
  - Only `memory/database.py` imports `sqlite3`.
  - `council` imports only `talos.models`, `talos.errors` and the standard library or Pydantic.
  - `sentinel` and `forge` import nothing from `memory`, `atlas`, `nexus` or `council`.
  - `atlas` may import `council`.
- **Commands:** run from the repository root with `uv run --offline --locked`. Each task ends with `pytest`, `ruff check .`, `ruff format --check .` and `mypy` passing.
- **Commits:** local on `phase-5` with no assistant attribution. No push or merge. `docs/design/web-dashboard.md` is never staged.
- **Platforms:** macOS is tested. Ubuntu is unverified.

## Review Focus
- **A writer's draft has the same bytes as one of its input drafts, written by another vendor.**
  - Lineage is looked up by attempt id, so that vendor is excluded through the input, not through the digest.
  - A vendor that only produced an identical but unused draft is not excluded (Task 4).
- **A reviewer's reply uses tricks.** Two each:
  - Duplicate JSON keys (`{"verdict":"fail","verdict":"pass"}`).
  - Ids in a different order or upper case.
  - `"criteria": []` with `"verdict": "pass"`.
  - Each is either correctly accepted (reordered ids) or `malformed`. None is a silent pass (Task 3).
- **Cancellation during review:**
  - Cancelling the goal while a review task runs ends the review cancelled and the writer `review_incomplete`, with no revision and no round.
  - Cancelling a writer that is pending for revision cascades to nothing that is already ended (Task 9).
- **The attempt budget is already 10 when a revision is due.** The task ends `review_failed` and waits for the owner. The budget never exceeds 10 (Task 2's decision table, tested in Task 7).
- **A review dispatch is too large** (a 1 MiB draft plus inputs). The review task waits with `input_too_large`, the writer shows "Under review", and nothing is accepted (Task 8).

---

### Task 1: Migration 0004 and retention
**Files:**
- Create: `memory/migrations/0004_review.sql`, `tests/unit/test_migration_0004.py`.
- Modify: `memory/retention.py`, `memory/scheduling.py` (`WaitReason.DEPENDENCY_UNVERIFIED`), `tests/unit/test_database.py` (version 4), `tests/privacy/test_retention.py`.

**Produces:** a migration that starts with `-- talos: foreign-keys-off` and rebuilds `tasks`. It copies every existing column and adds:

| Column | Type | Rule |
|---|---|---|
| `kind` | `'work' \| 'review'` | NOT NULL DEFAULT `'work'` |
| `reviews_execution` | id → `executions` | NULL; non-NULL exactly when `kind = 'review'`; UNIQUE |
| `review_level` | `none \| checks \| independent \| independent_and_owner` | NULL means inherit |
| `consequential` | 0/1 | NOT NULL DEFAULT 0 |
| `checks_digest` | digest → `content` | NULL |
| `criteria_count` | INTEGER 0..50 | NULL for rows from before Phase 5 |
| `revision_round` | INTEGER | NOT NULL DEFAULT 0, CHECK 0..2 |
| `acceptance` | `drafting \| checking \| under_review \| accepted \| awaiting_owner \| review_failed \| review_inconclusive \| review_incomplete \| not_applicable` | NOT NULL DEFAULT `'drafting'`; `not_applicable` exactly when `kind = 'review'` |

`wait_reason` also gains `dependency_unverified`.

The other schema changes:
- **`goals`:** `review_default` (closed set, NULL means none).
- **`executions`:** `vendor NAME NULL`. NULL means the lineage is unknown.
- **`attempt_sources(execution_id → executions CASCADE, position, kind, source_execution → executions NULL, source_verification → verifications NULL)`:**
  - PK (`execution_id`, `position`).
  - `kind` is `input`, `previous_draft`, `corrections` or `reviewed_draft`.
  - CHECK: exactly one of the two sources is set, and `corrections` uses `source_verification`.
- **`verifications`:**
  - Columns: `verification_id` PK id, `task_id` → tasks CASCADE, `execution_id` → executions UNIQUE, `digest`, `level`, `round` 0..2, `checks` (`passed|failed|skipped`), `review_task` → tasks NULL UNIQUE, `verdict` (`pass|fail|inconclusive` NULL), `reviewer_execution` NULL, `reviewer_vendor` NULL, `criteria_passed`, `criteria_failed`, `criteria_unclear` (NULL or ≥0), `corrections_digest` → content NULL, `decided_at` NULL, `invalidated_at` NULL.
  - CHECK: `verdict` is set together with `reviewer_execution`, `reviewer_vendor`, the three counts and `decided_at`.
- **`review_replies(review_execution PK → executions, verification_id → verifications, outcome, decided_at)`:** `outcome` is `valid`, `malformed`, `stale` or `contributor`.
- **`revisions(verification_id PK → verifications, task_id → tasks CASCADE, started_by, round NULL, started_at)`:**
  - `started_by` is `automatic` or `owner`.
  - CHECK: `round` is 1..2 exactly when `started_by = 'automatic'`.
  - UNIQUE (`task_id`, `round`).

**Retention:** `_digests_by_goal` also collects `checks_digest` and `verifications.corrections_digest`. A review task's `requirements_digest` is already covered.

- [ ] **Step 1: Write the failing tests** in `test_migration_0004.py`:
  - `test_populated_phase_4_state_migrates` stores a Phase 4 plan with a finished, a failed and a cancelled task at version 3, then migrates. Rows are kept, `kind='work'`, `acceptance='drafting'`, `revision_round=0`, `vendor IS NULL`, and `problems() == ()`.
  - `test_revision_round_and_kind_checks` asserts that `revision_round=3` and `kind='review'` without `reviews_execution` each raise `StateError`.
  - `test_one_verification_and_one_review_task_per_version` asserts that a second `verifications` row for one execution, and a second review task with the same `reviews_execution`, each raise `StateError`.
  - `test_one_revision_per_verification` asserts that a second `revisions` row for one verification raises.
  - In `test_retention.py`, `test_purge_keeps_and_removes_review_content` covers corrections and check specs, which follow their goal.
- [ ] **Step 2: Run them.** `uv run --offline --locked pytest tests/unit/test_migration_0004.py -q`. Expected: FAIL (no migration 0004).
- [ ] **Step 3: Write `0004_review.sql`** and update retention and `WaitReason`.
- [ ] **Step 4: Run the full suite.** Expected: all pass, including the 0002 tests, which use a dynamic migration count.
- [ ] **Step 5: Commit.** `feat: migration 0004 for verification, lineage and revisions`.

### Task 2: Council: levels, criteria and checks
**Files:**
- Create: `council/levels.py`, `council/criteria.py`, `council/checks.py`, `tests/unit/test_council.py`.
- Modify: `tests/privacy/test_boundaries.py` (rule: `council` imports only `talos.models`, `talos.errors`, stdlib and Pydantic).

**Produces:**
- `levels.py`:
  - `class ReviewLevel(StrEnum)` with `NONE`, `CHECKS`, `INDEPENDENT`, `INDEPENDENT_AND_OWNER`.
  - `def effective_level(task: ReviewLevel | None, goal: ReviewLevel | None, consequential: bool) -> ReviewLevel`.
- `criteria.py`:
  - `MAX_CRITERIA = 50`.
  - `def criterion_ids(count: int) -> tuple[str, ...]`.
  - `def encode_criteria(items: tuple[bytes, ...]) -> bytes`: canonical JSON `{"criteria":[{"id":"c1","text":"…"}]}` with `sort_keys=True`, `separators=(",", ":")` and `ensure_ascii=True`.
- `checks.py`:
  - `class StructureChecks(StrictModel)` with fields:
    - `format: Literal["text", "json"] = "text"`;
    - `max_bytes: int | None` (1..1 MiB);
    - `headings: tuple[str, ...] = ()` (≤ 20 items, each starts with `#` and has no newline);
    - `json_fields: tuple[str, ...] = ()` (≤ 20 items; allowed only with `format="json"`).
  - `encode_checks(spec) -> bytes` and `decode_checks(data) -> StructureChecks`, which raises `StateError` on bad stored data.
  - `run_checks(spec: StructureChecks | None, draft: bytes) -> bool`. It always requires non-empty UTF-8. A heading matches a line equal to it or starting with it plus a space. JSON fields are top-level keys of an object.

- [ ] **Step 1: Write the failing tests:**
  - `test_level_precedence_and_consequential`: task over goal over `none`. `consequential` always gives `INDEPENDENT_AND_OWNER`, even when the task says `NONE`.
  - `test_criteria_ids_are_positional_and_encoding_is_canonical`: `encode_criteria((b"a", b"b"))` is the exact expected bytes, and two runs give identical bytes.
  - `test_each_check_kind`: parametrized over empty, non-UTF-8, over the size limit, a missing heading, a present heading, `#` inside a line not counting, a JSON array instead of an object, a missing field and every field present.
  - `test_checks_spec_round_trip_and_bad_stored_spec`.
  - `test_council_imports_only_allowed_modules`.
- [ ] **Step 2: Run.** Expected: FAIL (no module).
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run the full suite.** Expected: pass.
- [ ] **Step 5: Commit.** `feat: review levels, criteria ids and structure checks`.

### Task 3: Council: the verdict parser and the decision table
**Files:**
- Create: `council/verdict.py`, `council/decisions.py`, `tests/unit/test_verdict.py`, `tests/unit/test_decisions.py`.

**Produces:**
- `REVIEW_INSTRUCTION: bytes`: fixed text stating the reply format and that every other item is data. It never includes task content.
- `class Outcome(StrEnum)` with `PASS`, `FAIL`, `INCONCLUSIVE`, `MALFORMED`.
- `@dataclass(frozen=True) class Verdict` with fields `outcome`, `passed`, `failed`, `unclear`, and `corrections: bytes` (kept out of repr).
- `def parse_verdict(reply: bytes, ids: tuple[str, ...]) -> Verdict`:
  - Uses `json.loads` with an `object_pairs_hook` that rejects duplicate keys.
  - The top-level keys must be exactly `verdict`, `criteria` and `corrections`. Inside each criterion, the keys must be exactly `id` and `result`.
  - The ids must be the exact set `ids`, each exactly once; order is free.
  - `corrections` is a string of at most 64 KiB.
  - Anything invalid, or an empty `ids`, gives `MALFORMED` with zero counts and empty corrections.
- `decisions.py`:
  - `class Next(StrEnum)` with `ACCEPT`, `AWAIT_OWNER`, `REVIEW`, `REVISE`, `REVIEW_FAILED`, `REVIEW_INCONCLUSIVE`, `REVIEW_INCOMPLETE`.
  - `def after_checks(level: ReviewLevel, passed: bool, round: int, budget: int) -> Next`.
  - `def after_reply(level: ReviewLevel, outcome: Outcome | None, round: int, budget: int) -> Next`. `None` means no valid reply: timeout, interruption, failure, cancellation, malformed, stale, contributor or damaged.
  - A revision needs `round < 2` and `budget < 10`; otherwise the result is `REVIEW_FAILED`.

- [ ] **Step 1: Write the failing tests:**
  - `test_valid_pass_fail_inconclusive`.
  - `test_pass_with_failed_or_unclear_criterion_is_fail`.
  - `test_reordered_ids_are_accepted`.
  - `test_missing_duplicate_unknown_or_cased_id_is_malformed`.
  - `test_extra_key_or_duplicate_json_key_is_malformed`.
  - `test_empty_criteria_list_with_pass_is_malformed`.
  - `test_invalid_json_utf8_and_oversized_corrections_are_malformed`.
  - `test_repr_hides_corrections`.
  - `test_instruction_is_fixed_text_without_placeholders`.
  - `test_after_checks_table` and `test_after_reply_table`: every row of the design's outcome table, plus budget 10 giving `REVIEW_FAILED` and round 2 giving `REVIEW_FAILED`.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run the full suite.** Expected: pass.
- [ ] **Step 5: Commit.** `feat: strict verdict parser and the review decision table`.

### Task 4: Lineage recorded at begin
**Files:**
- Modify: `forge/journal.py`, `forge/dispatcher.py`, `memory/journal.py`, and the tests that call `begin` directly (`tests/unit/test_journal.py` and the scheduler helpers).
- Create: `memory/verification.py` (contributors only for now), `tests/unit/test_lineage.py`.
- Note: the `corrections` reference check needs the `verifications` table from Task 1.

**Produces:**
- `forge/journal.py`: `class AttemptSource(StrictModel)` with fields `kind: Literal["input", "previous_draft", "corrections", "reviewed_draft"]` and `reference` (a 32-hex id).
- `DispatchJournal.begin(task_id, destination_id, decide, *, vendor: str, sources: tuple[AttemptSource, ...] = ())`.
- `DispatchRequest.sources: tuple[AttemptSource, ...] = ()`. The dispatcher passes `vendor=destination.vendor` and `sources=request.sources`.
- `SqliteJournal.begin` writes `executions.vendor` and one `attempt_sources` row per source, in the same transaction:
  - `input`, `previous_draft` and `reviewed_draft` references must be finished executions with an artifact.
  - `corrections` references must be a verification with a verdict.
  - Anything else raises `StateError` before `decide` is called.
- `VerificationStore(database, content, clock).contributors(execution_id) -> frozenset[str] | None` is the union of:
  - the execution's own vendor;
  - for each `input` or `previous_draft` source, that source execution's contributors, recursively;
  - for each `corrections` source, that verification's `reviewer_vendor`.

  Any NULL vendor along the way gives `None`. Memoized per call; a cycle is impossible because sources must already be finished.

- [ ] **Step 1: Write the failing tests** in `test_lineage.py`:
  - `test_begin_records_vendor_and_sources`.
  - `test_unknown_source_refused_before_decide`: `decide` is never called.
  - `test_contributors_include_upstream_at_any_depth`: chain A (vendor b) → B (vendor c) → C (vendor a), so the contributors of C are `{a, b, c}`.
  - `test_contributors_follow_attempt_not_bytes`: an unrelated execution with an identical digest by vendor `d` is not included.
  - `test_previous_draft_and_corrections_count`.
  - `test_null_vendor_anywhere_is_unknown`: a Phase 4 row gives `None`.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.** Update the existing direct `begin` callers to pass `vendor=`.
- [ ] **Step 4: Run the full suite.** Expected: pass, with every Phase 2 to 4 test unchanged in meaning.
- [ ] **Step 5: Commit.** `feat: record each attempt's vendor and exact sources for review lineage`.

### Task 5: Plans carry review settings
**Files:**
- Modify: `atlas/plan.py`, `memory/plans.py`, `memory/records.py` (`create_task` keyword columns), `tests/scheduling_world.py` (`planned(..., criteria=("synthetic criterion",), level=None, checks=None, consequential=False)`), `tests/unit/test_plan.py`, `tests/unit/test_plans.py`.

**Produces:**
- **`PlannedTask`:**
  - `criteria: tuple[bytes, ...] = ()`, kept out of repr and serialization (at most 50 items, each non-empty UTF-8).
  - `review_level: ReviewLevel | None = None`.
  - `consequential: bool = False`.
  - `checks: StructureChecks | None = None`, kept out of repr and serialization.
- **`Plan`:** `review_default: ReviewLevel | None = None`.
- **`validate_plan` also refuses:**
  - an effective level of `independent` or above with no criteria;
  - more than 28 inputs at an effective level of `checks` or above.
- **`PlanStore.store`:**
  - Saves `encode_criteria(...)` as the criteria content and `criteria_count = len(criteria)`.
  - Saves `encode_checks` as `checks_digest`, plus `review_level`, `consequential` and `goals.review_default`, all in the existing transaction.

- [ ] **Step 1: Write the failing tests:**
  - `test_review_level_without_criteria_is_refused`.
  - `test_consequential_without_criteria_is_refused`.
  - `test_more_than_28_inputs_with_checks_is_refused`.
  - `test_stored_criteria_have_stable_ids_after_reopen`: store, close and reopen, then the content decodes to ids `c1..c3` in plan order.
  - `test_review_settings_are_stored_without_text_in_rows`: no row value equals any criterion, heading or field text.
  - `test_plan_repr_hides_criteria_and_checks`.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.** Phase 4 tests keep passing because `planned()` defaults to one criterion and level `None`.
- [ ] **Step 4: Run the full suite.** Expected: pass.
- [ ] **Step 5: Commit.** `feat: plans declare review levels, criteria items and structure checks`.

### Task 6: The verification store
**Files:**
- Modify: `memory/verification.py`, `memory/scheduling.py` (facts).
- Create: `tests/unit/test_verification_store.py`.

**Produces** (each method is one transaction; names are binding):

- **Types:**
  - `class Draft(StrictModel)`: `task_id`, `execution_id`, `digest`, `level: ReviewLevel`, `round`, `budget`, `checks_digest: str | None`, `criteria_count`.
  - `class EndedReview(StrictModel)`: `review_task`, `verification_id`, `writer_task`, `writer_execution`, `state: TaskState`, `execution_id: str | None` (its latest finished execution with an artifact), `vendor: str | None`.
- **Queries:**
  - `drafts_to_verify() -> tuple[Draft, ...]`: work tasks in `draft_ready` whose latest successful execution has no verification.
  - `reviews_to_settle() -> tuple[EndedReview, ...]`: review tasks with no `verdict` yet, where either:
    - the task ended (`draft_ready`, `failed`, `interrupted`, `cancelled`, `abandoned`) and its latest execution has no `review_replies` row; or
    - the task has no execution but is `cancelled` or `abandoned`.
- **Recording results:**
  - `accept(draft, checks: Literal["passed", "skipped"], *, awaiting_owner: bool = False) -> None`.
  - `open_review(draft, checks: Literal["passed", "skipped"], label: ContentLabel) -> str`. It inserts the verification, then the review task:
    - `kind='review'`, `role='reviewer'`, `reviews_execution`, `attempt_budget=1`, `acceptance='not_applicable'`;
    - requirements = `REVIEW_INSTRUCTION`, criteria = the writer's criteria digest;
    - a dependency on the writer.

    It sets the writer to `under_review` and returns the review task id.
  - `settle_review(review: EndedReview, outcome: Literal["valid", "malformed", "stale", "contributor"] | None, verdict: Verdict | None, then: Next) -> None` (D-049): one transaction that writes the `review_replies` row (when there is an execution), fills the verification for `valid`, saves the corrections as content, and applies `then`: acceptance, owner wait, or `start_revision(automatic)`.
- **Changing the writer:**
  - `set_acceptance(task_id, acceptance) -> None`.
  - `fail_checks(draft, then: Literal["revise", "review_failed"]) -> None`: inserts a verification with `checks='failed'`, then either runs `start_revision(that id, "automatic")` or sets `review_failed`, all in one transaction.
  - `start_revision(verification_id, started_by: Literal["automatic", "owner"]) -> None`, in one transaction:
    - inserts `revisions` (with round = current + 1 when automatic);
    - returns the writer to `pending` with `attempt_budget + 1`, `ended_at`, `ready_since` and the wait fields cleared, `acceptance='drafting'`;
    - increments `revision_round` when automatic;
    - sets `invalidated_at` on every earlier verification of the task.
- **Revision inputs:** `revision_sources(task_id) -> tuple[str, str | None, str] | None` returns the previous execution, the corrections digest and the verification id of the latest revision. It returns `None` when the task has no revision.
- **`TaskFacts` gains** (defaults keep Phase 4 constructions valid):
  - `kind: Literal["work", "review"] = "work"`;
  - `reviews_execution: str | None = None`;
  - `unverified: tuple[str, ...] = ()`: dependencies whose acceptance is neither `accepted` nor `not_applicable` and that are `draft_ready`, or are pending with `revision_round > 0`;
  - `acceptance: str = "drafting"`, `level: ReviewLevel = ReviewLevel.NONE`, `revision_round: int = 0`;
  - `reviewer_waiting: WaitReason | None = None` (the current review task's wait reason).

- [ ] **Step 1: Write the failing tests:**
  - `test_drafts_to_verify_lists_only_unverified_latest_drafts`.
  - `test_open_review_creates_one_task_and_repeating_raises`.
  - `test_record_reply_twice_for_one_execution_raises`.
  - `test_start_revision_twice_for_one_verification_raises_and_changes_nothing`.
  - `test_third_automatic_round_is_refused_by_the_database`.
  - `test_revision_invalidates_earlier_verifications`.
  - `test_corrections_stored_as_content_never_in_rows`.
  - `test_facts_report_unverified_dependencies`.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run the full suite.** Expected: pass.
- [ ] **Step 5: Commit.** `feat: verification store with one result per version and one revision per verdict`.

### Task 7: The review step
**Files:**
- Create: `nexus/review.py`, `tests/unit/test_review_step.py`.

**Produces:** `class ReviewStep(verification: VerificationStore, scheduling: SchedulingStore, records: Records, content: ContentStore)` with `advance() -> None`.

- **For each `Draft`:**
  - Level `none`: `accept(d, "skipped")`.
  - Otherwise, read the draft (if it is not intact: `set_acceptance(review_incomplete)`, with no verification row).
  - Run `run_checks(decode_checks(...) if checks_digest else None, bytes)`, then map `after_checks`:
    - `ACCEPT` → `accept(passed)`.
    - `REVIEW` → `open_review` with the label derived from the review items.
    - `REVISE` → `fail_checks(d, "revise")`.
    - `REVIEW_FAILED` → `fail_checks(d, "review_failed")`.
- **For each `EndedReview`:** classify, then map `after_reply`:
  - no execution, or no artifact → `None` (the reply-less path; record the reply row when there is an execution);
  - `writer_execution` is not the writer's current draft, or its verification is invalidated → `stale`, with the writer unchanged;
  - reviewer vendor in `contributors(writer_execution)`, or contributors unknown → `contributor`;
  - otherwise `parse_verdict(reply, criterion_ids(count))` → `valid` or `malformed`.
  - Map the outcome to `accept`, `awaiting_owner`, a revision, or the acceptance values.
  - A writer whose review task is pending or running again after an owner retry goes back to `under_review`.

Each draft or review commits on its own, so a fault in one leaves the rest for the next cycle.

- [ ] **Step 1: Write the failing tests.** These are store-level, with a fake draft written directly through the journal:
  - `test_none_accepts_and_marks_not_reviewed`.
  - `test_checks_pass_accepts_and_failing_checks_revise_without_review`.
  - `test_failing_check_is_not_overruled_by_a_pass`: a pass is recorded on a version whose checks failed, and no acceptance happens.
  - `test_independent_opens_one_review_task`.
  - `test_valid_pass_accepts_and_owner_level_awaits_owner`.
  - `test_valid_fail_revises_until_round_two_then_waits_for_owner`.
  - `test_budget_ten_ends_review_failed`.
  - `test_inconclusive_waits_without_spending_a_round`.
  - `test_timeout_interruption_failure_cancellation_and_malformed_spend_no_round`: parametrized.
  - `test_late_reply_for_older_version_is_stale_even_with_identical_bytes`.
  - `test_contributor_verdict_is_refused_at_save`.
  - `test_advance_twice_is_a_no_op`: run `advance()` twice and compare a full table dump.
  - `test_reply_and_its_state_change_commit_together` (D-049): a fault injected after the reply row is written rolls back the whole settle; the next `advance()` settles it once.
  - `test_crash_between_steps_is_recovered`: patch the store to raise after each commit point, reopen, `advance()`, then assert one revision, one review task per version, and the round unchanged by the repeat.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run the full suite.** Expected: pass.
- [ ] **Step 5: Commit.** `feat: idempotent review step from draft to acceptance`.

### Task 8: Requests, routing and the scheduler
**Files:**
- Modify: `nexus/requests.py`, `nexus/router.py`, `nexus/readiness.py`, `nexus/scheduler.py`, `memory/scheduling.py` (`input_content` also returns source execution ids), `tests/scheduler_world.py`.
- Create: `tests/unit/test_review_requests.py`, `tests/unit/test_review_scheduling.py`.

**Produces:**
- **`build_request`:**
  - Work tasks: unchanged items, plus `sources` (one `input` per input draft execution).
  - Work tasks with `revision_sources(...)`: also the previous draft (its artifact label) and the corrections (labelled with the review task's label), plus the matching `previous_draft` and `corrections` sources.
  - Review tasks: `purpose=Purpose.REVIEW`. Items are `REVIEW_INSTRUCTION` (writer label), the writer's requirements, the criteria document, the exact draft at `reviews_execution` (artifact label), and the input drafts recorded as that execution's `input` sources. Sources (D-050): one `reviewed_draft` for `reviews_execution` and one `input` per input draft sent.
  - The existing item-count and byte limits apply, and `INPUT_TOO_LARGE` stays a waiting reason.
- **`route(..., excluded_vendors: frozenset[str] | None = frozenset())`:** `None` means no destination; otherwise it drops destinations whose vendor is excluded. The scheduler passes `contributors(facts.reviews_execution)` for review tasks.
- **`readiness`:** after `DEPENDENCIES`, a work task with any `unverified` dependency returns `DEPENDENCY_UNVERIFIED`. A review task treats its writer dependency as met when that writer is `draft_ready`.
- **Scheduler:**
  - `Scheduler(..., review: ReviewStep)`; `_cycle` calls `self._review.advance()` after `expire_cooldowns()`.
  - `build_scheduler(..., cloud_2: Behaviour | None = None, table: RoutingTable = TABLE)` wires `fake-cloud-2` (vendor `c`).
  - `REVIEW_TABLE` lists all three destinations for every role.
  - `reviewing(verdicts: Callable[[ProviderRequest], bytes])` is a fake that answers review-purpose requests.

- [ ] **Step 1: Write the failing tests:**
  - `test_review_request_carries_exact_version_and_writer_inputs`.
  - `test_review_attempt_records_reviewed_draft_and_input_sources` (D-050).
  - `test_revision_request_carries_previous_draft_and_corrections_with_labels`.
  - `test_review_routing_excludes_writer_vendor`: the writer runs on `fake-cloud` (b), and the review goes to `fake-cloud-2` (c), never to b.
  - `test_review_routing_excludes_upstream_vendor`: the input is written on c and the writer on b. The review must go to local (a), and with local missing from the table it waits `no_destination`.
  - `test_reviewer_of_corrections_is_excluded_for_the_revision`.
  - `test_unknown_lineage_waits_for_reviewer`.
  - `test_reviewer_needs_review_purpose_grant`: the task is internal with an execution grant only, so the review task waits `awaiting_approval`. After a review grant and `Wake.GRANTS`, it runs.
  - `test_restricted_draft_reviewed_only_locally`.
  - `test_oversized_review_waits_input_too_large`.
  - `test_dependents_wait_unverified_until_accepted_and_never_under_owner_level`.
  - `test_full_run_fail_revise_pass`: round 1 fails, round 2 passes, then the dependent runs on the accepted second draft.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run the full suite.** Expected: pass, and the Phase 4 scheduler tests still use `TABLE`.
- [ ] **Step 5: Commit.** `feat: review tasks routed away from every contributor, revisions and gated dependents`.

### Task 9: Status, owner decisions and cancellation
**Files:**
- Modify: `nexus/status.py`, `nexus/scheduler.py` (`retry`), `memory/verification.py` (`owner_revision`), `src/talos/__main__.py` (`task retry`), `tests/unit/test_status.py`, `tests/unit/test_task_commands.py`.
- Create: `tests/unit/test_review_status.py`.

**Produces:**
- **`task_status` for work tasks with a draft, per the design:**
  - "Draft ready · not reviewed";
  - "Checks passed · not reviewed";
  - "Awaiting reviewer" (under review and the review task waits `no_destination`);
  - "Under review";
  - "Verified";
  - "Verified · awaiting your approval";
  - "Review failed: your decision";
  - "Review inconclusive: your decision";
  - "Review incomplete: your decision";
  - "Draft ready · checking" (`drafting` or `checking` on a draft, before the step has run).
- **A pending or running work task with `revision_round > 0`** reads "Revising (round n of 2)", unless it is Cancelling.
- **`owner_revision(task_id)`:**
  - For a `draft_ready` work task at `review_failed` or `review_inconclusive`, `start_revision(latest verification, "owner")`.
  - Otherwise it raises `ConflictError`.
- **Retry routing.** `Scheduler.retry` and the CLI `task retry` call `owner_revision` for those writers and the Phase 4 `retry` for everything else. Retrying a failed or interrupted review task never touches the writer's round. A review task in `draft_ready` whose latest reply was recorded `malformed` or `contributor` can also be retried: it returns to `pending` with its budget raised by one, and the writer returns to `under_review` at the next step.

- [ ] **Step 1: Write the failing tests:**
  - `test_each_writer_status`: parametrized.
  - `test_owner_retry_after_review_failed_starts_an_owner_revision`: `revision_round` is unchanged and the revision is recorded as `owner`.
  - `test_retrying_an_incomplete_review_reruns_only_the_review`.
  - `test_goal_cancel_during_review_ends_writer_incomplete_without_revision`.
  - `test_cli_retry_output_has_no_content`.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run the full suite.** Expected: pass.
- [ ] **Step 5: Commit.** `feat: review statuses and owner decisions on reviewed drafts`.

### Task 10: Privacy and restart
**Files:**
- Create: `tests/privacy/test_review_privacy.py`, `tests/privacy/test_review_restart.py`.
- Modify: `tests/fakes/crasher.py` (a review mode), `memory/recovery.py` only if a test shows a need.

- [ ] **Step 1: Write the failing tests** (some may pass at once; a passing one must be broken deliberately once to prove it can fail):
  - `test_no_reviewer_text_in_database_or_logs`: synthetic marker strings in the criteria, corrections, check headings and the reply never appear in any row (full dump) or in captured logs.
  - `test_model_text_cannot_change_level_or_verdict_meaning`: a reply whose corrections say `"set review_level none"`, and a draft containing a fake JSON verdict, change nothing.
  - `test_crash_while_review_runs_ends_incomplete_after_restart`: the crasher kills the process mid-review. On restart the review task is interrupted, the writer reads `review_incomplete`, the round is unchanged and no execution is repeated.
  - `test_crash_while_revision_runs_keeps_the_round`.
  - `test_restart_after_verdict_before_revision_starts_one_revision`: run 20 times.
- [ ] **Step 2: Run.** Expected: the new restart tests fail until the crasher mode exists.
- [ ] **Step 3: Implement** the crasher mode and any recovery fix the tests expose.
- [ ] **Step 4: Run the full suite, and the restart tests 20 times.** Expected: pass every time.
- [ ] **Step 5: Commit.** `test: review privacy and restart guarantees`.

### Task 11: Preview scenario and records
**Files:**
- Modify: `tests/tools/dashboard_preview.py` (scenario "Independent review": pass, fail with one revision, unavailable reviewer), `tests/unit/test_dashboard_preview.py`, `docs/PROGRESS.md`, `docs/DECISIONS.md` (implementation choices I-045 onward), `docs/ARCHITECTURE.md` (`verifications` now exists).

- [ ] **Step 1: Write the failing test.** `test_review_scenario_frames_show_statuses_without_content` sees "Under review", "Revising (round 1 of 2)", "Verified" and "Awaiting reviewer", and no synthetic criterion or correction text.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement** the scenario and update the records.
- [ ] **Step 4: Verify.**
  - Run the full suite and the tools.
  - Regenerate the preview into the scratchpad and open it once.
  - Do a fresh clone into an empty `UV_CACHE_DIR` and test on Python 3.12 and 3.14.
  - Run deliberate breakage checks: remove the lineage recursion, the duplicate-key hook, the round CHECK, the revision PK and the dependent gate, one at a time. Each must fail a test.
- [ ] **Step 5: Commit.** `docs: Phase 5 progress, implementation choices and review preview`.

---

## Execution
- **Method:** the owner's established method applies: inline execution of all 11 tasks, then one fresh reviewer on the most capable model for the whole branch.
- **After the review:** fix Critical and Important findings test-first, then report the hash and the test results.
- **Hold:** no merge or push without sign-off.
