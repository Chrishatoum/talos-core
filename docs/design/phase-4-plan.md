# Phase 4 Scheduler Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** TALOS stores a validated plan and runs it with fake workers. Ready tasks run in parallel within capacity, go to destinations chosen by fixed rules, and record why each one waits. After a restart, readiness is recomputed and nothing is retried.

**Architecture:** SQLite holds task state, waiting reasons, routing decisions, destination pauses and task events (migration 0002). `memory/scheduling.py` owns that SQL. `nexus` holds pure readiness, routing and request building, plus one asyncio scheduler that keeps worker handles, timers and wake-up signals in memory and dispatches through the existing dispatcher and journal.

**Tech Stack:** Python 3.12+ standard library, Pydantic, pytest. No new dependencies.

**Spec:** [phase-4-scheduler.md](phase-4-scheduler.md) (D-030 to D-037). SAFETY.md is normative.

## Global Constraints
- Trusted plans, synthetic data and fake workers only. No provider, credential or personal data. No command starts the scheduler (D-033).
- No automatic retry. Only an owner decision returns a failed or interrupted task to `pending` (D-030).
- Restricted or unlabelled effective labels route only to local processors. Never fall back from local-only to cloud.
- A dispatch carries only stored task text and the declared input drafts, with stored labels. Sentinel judges each item immediately before the call.
- At most 32 tasks per plan and 30 inputs per task. A dispatch holds at most 32 items, and its total input is at most 1 MiB.
- Aging: one point per 10 minutes ready, effective priority capped at 9.
- Cooldowns:
  - `unavailable`: 5 minutes.
  - `rate_limited`: the reported delay. With no delay, paused until the owner clears it.
  - `auth_error`: paused until the owner clears it.
- Only `memory/database.py` imports `sqlite3`. `sentinel` and `forge` do not import `memory`, `atlas` or `nexus`. `atlas` imports nothing from `memory` or `nexus`.
- Database rows hold ids, closed values, times, digests and counts only. Errors use fixed messages raised `from None`.
- Commands from the repository root with `uv run --offline --locked`. Each task ends with `pytest`, `ruff check .`, `ruff format --check .` and `mypy` passing.
- Commits stay local on `phase-4`, with no assistant attribution. No push or merge.
- macOS is tested. Ubuntu is unverified.

## Review Focus
- **An input draft is altered or removed after its producer finished.** The task waits with `content_damaged` and is never dispatched (Task 5).
- **A grant is revoked while a task waits for capacity.** Its next check is denied and it waits with `awaiting_approval`, with no call (Task 7).
- **A diamond graph:** two parents feed one child. The child runs once, after both parents, with both drafts in plan order (Task 7).
- **A goal is cancelled while one task waits for approval and another runs.** The first becomes `cancelled` at once. The second shows Cancelling, then Cancelled (Task 9).
- **The clock steps backwards.** Aging never goes below the goal priority or above 9 (Task 7).

---

### Task 1: Migration 0002 and the foreign-keys-off mode
**Files:**
- Create: `memory/migrations/0002_scheduling.sql`, `tests/unit/test_migration_0002.py`.
- Modify: `memory/database.py`, `memory/records.py` (`TaskState.ABANDONED`), `memory/recovery.py`, `memory/retention.py`, `tests/unit/test_database.py`.

**Produces:**
- **Foreign-keys-off marker.** A migration whose first line is exactly
  `-- talos: foreign-keys-off` runs as follows:
  1. `PRAGMA foreign_keys=OFF` before `BEGIN IMMEDIATE`.
  2. The statements.
  3. `PRAGMA foreign_key_check`; any row raises `StateError`, which rolls back.
  4. `COMMIT`.
  5. `PRAGMA foreign_keys=ON` in a `finally`, so it runs on success and on failure.
- **0002 schema:**
  - `tasks` is rebuilt with state `abandoned` added and new columns:
    - `wait_reason`: NULL, or one of `dependencies`, `dependency_unresolved`,
      `content_damaged`, `awaiting_approval`, `policy_blocked`, `input_too_large`,
      `no_destination`,
      `destination_paused`, `capacity`.
    - `wait_destination NAME NULL`, present only for `awaiting_approval`,
      `destination_paused` and `capacity`.
    - `ready_since TIME NULL`.
    - `cancel_requested_at TIME NULL`.
    - The ended-state check also covers `abandoned`.
  - `goals` gains `scope NAMES NOT NULL DEFAULT ''`. A check allows an empty scope only
    for rows from before Phase 4, and new goals require a non-empty scope.
  - New table `task_inputs(task_id → tasks CASCADE, depends_on → tasks CASCADE, position)`,
    with PK (`task_id`, `position`) and UNIQUE (`task_id`, `depends_on`).
  - New table `route_decisions(task_id → tasks CASCADE, sequence, decided_at,
    destination_id NAME NULL, reason)`, with PK (`task_id`, `sequence`). `reason` is one of
    `chosen`, `no_destination`, `destination_paused`, `capacity`, `awaiting_approval`,
    `policy_blocked`, `input_too_large`.
  - New table `destination_states(destination_id NAME PK, state, until TIME NULL, reason,
    changed_at)`:
    - `state` is `cooling` or `paused`.
    - `until` is present exactly when `cooling`.
    - `reason` is `unavailable`, `rate_limited` or `auth_error`.
  - New table `task_events(task_id → tasks CASCADE, sequence, at, kind)`, with PK
    (`task_id`, `sequence`). `kind` is one of `cancel_requested`, `cancelled_by_dependency`,
    `cancel_after_completion`, `retried`, `abandoned`.
  - Destination clearing is logged in `destination_states` history, not in `task_events`.
- **Reconciliation.** `reconcile` sets a task with `cancel_requested_at` to `cancelled` with
  `ended_at`, and every other running task to `interrupted`. The attempt record is
  interrupted in both cases.
- **Retention.** Ended means `draft_ready`, `cancelled` or `abandoned`. `failed` no longer
  counts as ended.

- [ ] **Step 1: Failing tests.**
  - `test_upgrade_keeps_phase_3_state`: build a populated Phase 3 database by applying only
    0001 from a copied migrations directory; goals, tasks, dependencies, decisions,
    executions, artifacts, grants. Open with all migrations. Every row and value survives,
    `version == 2`, `foreign_keys` is 1 and `problems() == ()`.
  - `test_failed_fk_off_migration_changes_nothing_and_restores_enforcement`: a broken 0003
    with the marker.
  - `test_foreign_key_finding_refuses_commit`: a 0003 with the marker that leaves a dangling
    reference.
  - `test_abandoned_and_wait_columns_are_checked`: one refused row per new check.
  - `test_reconcile_settles_cancel_requested_as_cancelled`.
  - `test_failed_task_keeps_its_goal_from_purge`.
- [ ] **Step 2:** Run. Expected: failures on version 1 and the missing columns.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Full checks pass. Existing Phase 3 tests that expect `version == 1`
  change to `2`, with no other assertion changed.
- [ ] **Step 5:** Commit `feat: migrate to the scheduling schema`.

### Task 2: Trusted plans
**Files:** Create `atlas/plan.py`, `tests/unit/test_plan.py`.

**Produces:**
```python
class Role(StrEnum): WRITER = "writer"; REVIEWER = "reviewer"; RESEARCHER = "researcher"
class PlannedTask(StrictModel):
    key: Name; role: Role; label: ContentLabel; requirements: bytes; criteria: bytes
    attempt_budget: int (1..10) = 1
    depends_on: tuple[Name, ...] = (); inputs: tuple[Name, ...] = ()
class Plan(StrictModel):
    goal: Goal; goal_text: bytes; scope: frozenset[Name] (min 1)
    tasks: tuple[PlannedTask, ...] (1..32)
class PlanError(TalosError)  # in errors.py, fixed messages
def validate_plan(plan: Plan, registry: PolicyRegistry) -> tuple[str, ...]  # keys in topological order
```
- `Goal` is the Phase 3 model.
- Content fields are excluded from repr and serialization, as in `ContentItem`.
- `validate_plan` raises `PlanError` on the first problem:
  - duplicate key;
  - unknown dependency or input;
  - input not among the dependencies;
  - more than 30 inputs;
  - cycle (Kahn's algorithm, ties broken by key);
  - label domain or category not in the registry;
  - `SECRET` label;
  - task label domains outside `scope`;
  - `scope` outside the registry.

- [ ] **Step 1: Failing tests.**
  - `test_valid_plan_orders_dependencies_first`.
  - Parametrized `test_invalid_plan_is_refused`: duplicate, unknown dependency, unknown
    input, input not a dependency, 31 inputs, 33 tasks, cycle of two, self cycle, `SECRET`,
    out-of-scope domain, unknown category, unknown scope domain.
  - `test_plan_repr_has_no_content` (synthetic marker).
- [ ] **Step 2:** Expected: import error.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Full checks pass.
- [ ] **Step 5:** Commit `feat: validate trusted plans`.

### Task 3: Storing a plan
**Files:** Create `memory/plans.py`, `tests/unit/test_plans.py`.

**Consumes:** `Plan`, `validate_plan`, `Records`.

**Produces:** `PlanStore(database, records)`:
- `store(plan: Plan, registry: PolicyRegistry) -> dict[str, str]`: returns a key → task id
  map.
- Validates first, then writes in one transaction: the goal with its scope, the tasks in
  topological order, the dependencies and the `task_inputs` positions.
- Task ids are new identifiers.
- Repeating `store` with the same goal id raises `ConflictError` and changes nothing.

- [ ] **Step 1: Failing tests.**
  - `test_plan_is_stored_completely`: rows, inputs in order, scope.
  - `test_invalid_plan_stores_nothing`: no goal, no content row and no content file.
  - `test_failure_midway_stores_nothing`: patched `_commit`.
  - `test_same_goal_twice_is_refused`.
- [ ] **Step 2:** Expected: import error.
- [ ] **Step 3:** Implement. Write the content files before the transaction, so that a
  failure leaves only files with no row, which startup removes.
- [ ] **Step 4:** Full checks pass.
- [ ] **Step 5:** Commit `feat: store plans in one transaction`.

### Task 4: Scheduling records and owner decisions
**Files:** Create `memory/scheduling.py`, `tests/unit/test_scheduling_records.py`.

**Produces:**
```python
class WaitReason(StrEnum): ...  # the eight values from Task 1
class TaskFacts(StrictModel):
    task_id; goal_id; role: str; label: ContentLabel; state: TaskState
    priority: int; scope: frozenset[str]; created_at: datetime
    ready_since: datetime | None; wait_reason: WaitReason | None; wait_destination: str | None
    cancel_requested: bool
    dependencies: tuple[tuple[str, TaskState], ...]
    inputs: tuple[InputDraft, ...]  # in position order
class InputDraft(StrictModel): task_id: str; digest: str | None; label: ContentLabel | None
class DestinationState(StrictModel): destination_id; state: Literal["cooling", "paused"]
    until: datetime | None; reason: str
class SchedulingStore:
    def __init__(self, database, content, clock) -> None
    def pending(self) -> tuple[TaskFacts, ...]
    def facts(self, task_id: str) -> TaskFacts
    def set_waiting(self, task_id, reason: WaitReason | None, destination: str | None) -> None
    def mark_ready(self, task_id) -> None          # sets ready_since only if NULL
    def record_route(self, task_id, destination: str | None, reason: str) -> None  # skips a repeat
    def destination_states(self) -> dict[str, DestinationState]
    def cool(self, destination_id, until: datetime, reason: str) -> None
    def pause(self, destination_id, reason: str) -> None
    def clear_destination(self, destination_id) -> None
    def expire_cooldowns(self) -> None
    def request_cancel(self, task_id) -> tuple[str, ...]   # tasks now cancelled
    def cancel_goal(self, goal_id) -> tuple[str, ...]
    def settle_cancelled(self, task_id) -> None     # interrupted + requested -> cancelled
    def retry(self, task_id) -> None
    def abandon(self, task_id) -> tuple[str, ...]   # dependents cancelled
    def input_content(self, task_id) -> tuple[ContentItem, ...]  # verified drafts, stored labels
```
- `request_cancel`, in one transaction:
  - records `cancel_requested_at` and a `cancel_requested` event;
  - a pending task becomes `cancelled` with `ended_at`, and its ready and wait fields are
    cleared;
  - a running task stays running;
  - an ended task records `cancel_after_completion` and keeps its state and draft;
  - every unfinished transitive dependent becomes `cancelled` (or cancel-requested if
    running), with `cancelled_by_dependency`.
- `retry`: only `failed` or `interrupted`. The task returns to `pending`, `attempt_budget`
  goes up by 1 (refused at 10), `ready_since` and `cancel_requested_at` are cleared, and a
  `retried` event is recorded.
- `abandon`: only `failed` or `interrupted`. The task becomes `abandoned` with `ended_at`,
  and dependents are handled as in cancellation.
- No method deletes drafts, attempts, decisions or events.

- [ ] **Step 1: Failing tests.**
  - `test_pending_facts_include_dependency_states_and_inputs`.
  - `test_cancel_pending_ends_it_and_cascades`.
  - `test_cancel_running_only_requests`.
  - `test_cancel_after_completion_keeps_draft`.
  - `test_cascade_never_touches_ended_tasks`.
  - `test_retry_adds_one_attempt_and_resets_ready_since`.
  - `test_retry_refused_at_budget_10_and_for_other_states`.
  - `test_abandon_cascades`.
  - `test_route_repeat_is_not_appended`.
  - `test_mark_ready_keeps_first_time`.
  - `test_cooling_expires_and_paused_does_not`.
  - `test_input_content_refuses_altered_draft`.
- [ ] **Step 2:** Expected: import error.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Full checks pass.
- [ ] **Step 5:** Commit `feat: record scheduling state and owner decisions`.

### Task 5: Readiness and dispatch requests
**Files:** Create `nexus/readiness.py`, `nexus/requests.py`, `tests/unit/test_readiness.py`,
`tests/unit/test_requests.py`.

**Produces:**
- `effective_label(facts: TaskFacts) -> ContentLabel`: `derive_label` over the task label
  twice (instruction and criteria) and every input label. A missing input label counts as
  missing classification.
- `readiness(facts: TaskFacts) -> WaitReason | None`:
  - `content_damaged` if the task's own text or any input draft is missing or fails its
    digest (reported, never skipped; only the owner resolves it);
  - otherwise `dependency_unresolved` if any dependency is `failed`, `interrupted`,
    `cancelled` or `abandoned`;
  - otherwise `dependencies` if any dependency is not `draft_ready`;
  - otherwise keep `awaiting_approval`, `policy_blocked` and `input_too_large` as stored;
  - otherwise `None`.
- `build_request(facts, store, records) -> DispatchRequest | WaitReason`:
  - instruction: the requirements under the task label;
  - context: the criteria under the task label, then the input drafts in order;
  - scope: the goal scope;
  - purpose: `execution`;
  - `task_id`.
  - Returns `input_too_large` when the items exceed 32 or the total exceeds 1 MiB, and
    `content_damaged` when content fails its digest.

- [ ] **Step 1: Failing tests.**
  - `test_public_task_with_restricted_input_has_restricted_effective_label`.
  - `test_missing_input_label_counts_as_missing`.
  - `test_each_readiness_reason`.
  - `test_altered_input_or_own_text_is_content_damaged` (Review Focus).
  - `test_request_holds_only_stored_text_with_stored_labels`: marker bytes compared, labels
    equal.
  - `test_inputs_follow_plan_order`.
  - `test_thirty_inputs_fit_and_size_over_one_mib_waits`.
- [ ] **Step 2:** Expected: import error.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Full checks pass.
- [ ] **Step 5:** Commit `feat: compute readiness and build dispatches from stored content`.

### Task 6: Router
**Files:** Create `nexus/router.py`, `tests/unit/test_router.py`.

**Produces:**
```python
@dataclass(frozen=True)
class RoutingTable:
    capabilities: Mapping[str, frozenset[Role]]   # trusted wiring
    preference: tuple[str, ...]                   # destination ids in order
@dataclass(frozen=True)
class Route:
    destination_id: str | None
    reason: Literal["chosen", "no_destination", "destination_paused", "policy_blocked"]
def route(facts: TaskFacts, label: ContentLabel, registry: PolicyRegistry,
          table: RoutingTable, states: Mapping[str, DestinationState], now: datetime) -> Route
```
**Steps:**
1. Keep destinations that are registered, enabled processors with the role.
2. If the effective label's domains are not within scope, return `policy_blocked`.
3. If the effective classification is restricted or missing, keep local processors only.
4. If none remain, return `no_destination`.
5. Drop destinations that are cooling (until after `now`) or paused. If that empties the
   list, return `destination_paused` with the first one dropped.
6. Return the first remaining in `preference` order, then by id.

The router never looks at capacity or grants.

- [ ] **Step 1: Failing tests.**
  - `test_restricted_effective_label_routes_local_only`.
  - `test_unlabelled_input_routes_local_only`.
  - `test_no_local_processor_means_no_destination_never_cloud`.
  - `test_capability_filter`.
  - `test_paused_and_cooling_are_skipped_and_expired_cooling_is_not`.
  - `test_preference_then_id_order`.
  - `test_scope_failure_is_policy_blocked`.
  - `test_disabled_and_telegram_are_excluded`.
- [ ] **Step 2:** Expected: import error.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Full checks pass.
- [ ] **Step 5:** Commit `feat: route tasks deterministically`.

### Task 7: Scheduler core
**Files:**
- Create: `nexus/scheduler.py`, `tests/scheduler_world.py`, `tests/unit/test_scheduler.py`.
- Modify: `forge/capacity.py` (`on_release: Callable[[str], None] | None`, called when a slot
  closes).

**Produces:**
```python
class Wake(StrEnum): STARTED, ATTEMPT_ENDED, CANCEL, OWNER, GRANTS, CAPACITY, TIMER
class Scheduler:
    def __init__(self, dispatcher: Dispatcher, store: SchedulingStore, records: Records,
                 registry: PolicyRegistry, table: RoutingTable, capacity: CapacityLimiter,
                 clock: Clock) -> None
    def wake(self, cause: Wake) -> None
    async def run_until_idle(self) -> None   # tests: until nothing ready can start and nothing runs
    async def run(self) -> None
    async def stop(self) -> None             # cancels in-flight work, awaits cleanup
    def in_flight(self) -> frozenset[str]
```
**One cycle:**
1. `expire_cooldowns`.
2. For each pending task: compute readiness, then `set_waiting`. If ready, `mark_ready`.
3. Order ready tasks by effective priority, then `ready_since`, then id. Effective priority
   is `min(9, priority + floor(max(0, now - ready_since) / 10 min))`.
4. For each ready task not in flight: route it and record the route.
   - Not chosen: `set_waiting`.
   - Chosen: `build_request`, then a reason or a launch.
5. A launch adds the task to `in_flight` before its coroutine starts.
6. Arm a timer for the earliest `until`.

**Outcome handling:**
- `busy`: `capacity` on that destination; `ready_since` kept.
- `DisclosureDeniedError`:
  - `standing_grant_required` or `exact_grant_required`: `awaiting_approval` on that
    destination;
  - anything else: `policy_blocked`.
- `rate_limited`: cool the destination until now plus the delay, or pause it when the delay
  is `None`.
- `unavailable`: cool for 5 minutes.
- `auth_error`: pause.
- Then wake `ATTEMPT_ENDED`.
- **Errors are reported, never skipped (owner review).** Damaged content becomes the
  waiting reason `content_damaged`. Any other `StateError`, including a `ConflictError`
  from `begin` or from the store, is a fault: the scheduler stops launching, cancels and
  awaits its in-flight dispatches, and `run()` or `run_until_idle()` re-raises the error.
  The guards should make a refused `begin` impossible, so one means the state is not what
  the scheduler believes.
- `Wake.GRANTS` clears `awaiting_approval` on every pending task before the cycle. Other
  causes do not.

**`tests/scheduler_world.py`:**
- builds memory, a dispatcher with `FakeProvider`s for `fake-local` and `fake-cloud`, a
  `RoutingTable` and a scheduler;
- has `plan(...)` builders for chain, diamond, parallel branches and a restricted-input
  task;
- has a settable UTC clock.

- [ ] **Step 1: Failing tests.**
  - `test_chain_runs_in_dependency_order`.
  - `test_parallel_branches_overlap`: two fakes are both in a call at once.
  - `test_diamond_child_runs_once_with_both_drafts_in_order` (Review Focus).
  - `test_two_wakeups_launch_once`: call `wake` twice before the loop runs and inject a
    second cycle mid-launch; exactly one execution row.
  - `test_busy_waits_on_the_chosen_destination_without_reroute`: a cloud slot is held;
    the task waits `capacity` on fake-cloud while fake-local is idle; nothing is spent.
  - `test_release_wakes_and_starts_the_waiting_task`.
  - `test_grant_resolvable_denial_waits_and_grant_wake_dispatches`.
  - `test_floor_denial_is_policy_blocked_and_grant_wake_ignores_it`.
  - `test_revoked_while_waiting_for_capacity_waits_for_approval` (Review Focus).
  - `test_unavailable_cools_for_five_minutes_then_others_resume_without_retry`.
  - `test_rate_limit_with_delay_cools_and_without_delay_pauses`.
  - `test_auth_error_pauses_until_cleared`.
  - `test_restricted_input_runs_only_on_local`.
  - `test_older_low_priority_task_wins_a_slot_under_sustained_load`: one slot; a stream of
    priority-9 tasks; a priority-0 task starts by the 90-minute aging bound.
  - `test_ready_since_survives_capacity_waits_and_restart`.
  - `test_clock_stepping_back_does_not_lower_priority` (Review Focus).
  - `test_database_error_stops_the_scheduler_and_is_raised`: a patched commit fails
    during a cycle; in-flight work is cancelled and awaited; the error reaches the caller.
  - `test_refused_begin_is_a_fault_not_a_skip`.
- [ ] **Step 2:** Expected: import error.
- [ ] **Step 3:** Implement. No suspension point between `begin` and the provider call
  beyond what the dispatcher already allows.
- [ ] **Step 4:** Full checks pass.
- [ ] **Step 5:** Commit `feat: schedule ready tasks with wake-ups`.

### Task 8: Cancellation and cleanup status
**Files:** Create `nexus/status.py`, `tests/unit/test_cancellation.py`. Modify
`nexus/scheduler.py`.

**Produces:**
- `Scheduler.cancel_task(task_id)` and `Scheduler.cancel_goal(goal_id)`:
  1. Call `store.request_cancel` or `store.cancel_goal`.
  2. Cancel the coroutine of each in-flight task named.
  3. Wake `CANCEL`.
- When a cancelled dispatch returns, the journal has saved the attempt `interrupted`. Then
  call `settle_cancelled`.
- If the outcome committed first, the task keeps it.
- `task_status(facts, held: Callable[[str], bool], last_destination: str | None) -> str`
  returns one of:
  - `Pending: <reason> (<destination>)`;
  - `Running`;
  - `Cancelling`;
  - `Cancelled`;
  - `Cancelled · destination held` when `held(last_destination)`: cleanup is tracked per
    destination, not per attempt (owner review);
  - `Draft ready`;
  - `Failed`;
  - `Interrupted`;
  - `Abandoned`.
- `held` comes from `CapacityLimiter.is_held` or, after a restart, from the run ledger.

- [ ] **Step 1: Failing tests.**
  - `test_cancel_pending_and_waiting_tasks_end_at_once`.
  - `test_cancel_running_shows_cancelling_then_cancelled`.
  - `test_held_destination_shows_cancelled_destination_held`: a fake subprocess provider whose
    supervisor is lost, as in Phase 2's loss tests, so the destination is held.
  - `test_destination_held_after_restart_from_run_records`.
  - `test_completion_wins_race_keeps_draft_and_records_event`.
  - `test_interruption_wins_race_refuses_late_outcome`.
  - `test_goal_cancel_with_waiting_and_running_tasks` (Review Focus).
  - `test_propagation_leaves_drafts_and_attempts`.
  - `test_stop_cancels_in_flight_and_waits_for_cleanup`.
- [ ] **Step 2:** Expected: failures.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Full checks pass.
- [ ] **Step 5:** Commit `feat: cancel tasks and show cleanup separately`.

### Task 9: Restart
**Files:** Modify `tests/fakes/crasher.py`. Create `tests/privacy/test_scheduler_restart.py`.

The crasher gains a `scheduler` mode: it stores a diamond plan, runs the scheduler, and
exits at one of these points:
- `parent-running`;
- `cancel-requested` (a running task with a cancel request);
- `child-waiting-approval`.

- [ ] **Step 1: Failing tests.**
  - `test_restart_recomputes_and_retries_nothing` (parametrized over the three points):
    execution and task states, waiting reasons, `ready_since` kept, provider calls
    unchanged after a second `run_until_idle`.
  - `test_cancel_requested_settles_as_cancelled_on_restart`.
  - `test_interrupted_waits_for_owner_then_retry_runs_once`.
- [ ] **Step 2:** Expected: failures.
- [ ] **Step 3:** Implement whatever is missing.
- [ ] **Step 4:** Full checks pass.
- [ ] **Step 5:** Commit `feat: recompute scheduling after a restart`.

### Task 10: Owner commands
**Files:** Modify `__main__.py`. Create `tests/unit/test_task_commands.py`.

New commands, each taking `--config` and requiring TALOS stopped, through `open_memory`:
- `task retry <id>`, `task abandon <id>`, `task cancel <id>`;
- `goal cancel <id>`;
- `goal show <id>`: one line per task, with id, role, `task_status` and wait destination;
  `held` comes from the run ledger;
- `destination clear <id>`.

Output holds ids, roles, states, reasons and destinations only.

- [ ] **Step 1: Failing tests.**
  - `test_retry_and_abandon_commands`.
  - `test_cancel_commands_cascade`.
  - `test_goal_show_lists_reasons_and_destination_held`.
  - `test_destination_clear`.
  - `test_commands_refuse_while_state_is_held`.
  - `test_output_has_no_content`.
- [ ] **Step 2:** Expected: unknown command.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Full checks pass.
- [ ] **Step 5:** Commit `feat: add task, goal and destination commands`.

### Task 11: Documents and verification
**Files:** `README.md`, `docs/{ARCHITECTURE,THREAT_MODEL,GETTING_STARTED,DECISIONS,PROGRESS}.md`,
`tests/privacy/test_boundaries.py`.

- [ ] **Step 1:** Add boundary rules with violation self-tests:
  - `atlas` imports nothing from `memory` or `nexus`;
  - `forge` and `sentinel` import nothing from `atlas` or `nexus`;
  - no module under `src/talos` other than `nexus/scheduler.py` itself constructs a
    `Scheduler` (D-033: no command starts it).
- [ ] **Step 2:** Update the documents:
  - ARCHITECTURE: status as built.
  - THREAT_MODEL: new limitations, including the cleanup link by destination and no reroute
    on load.
  - GETTING_STARTED: the owner commands.
  - DECISIONS: implementation choices, awaiting review.
- [ ] **Step 3:** Break each of these on purpose and confirm a test fails:
  - the in-flight guard and `begin`'s pending check together;
  - effective label routing;
  - `awaiting_approval` versus `policy_blocked`;
  - the no-reroute rule;
  - aging;
  - cancellation settling;
  - destination-held status;
  - errors reported instead of skipped;
  - the race rule;
  - propagation sparing ended tasks;
  - the foreign-key check before commit.
- [ ] **Step 4:** In a fresh clone with an empty cache:
  - `uv sync --locked`;
  - tests on Python 3.12 and 3.14;
  - ruff, format and mypy;
  - restart tests 20 times.
- [ ] **Step 5:** Record results in PROGRESS. Commit `docs: record Phase 4 results`.
