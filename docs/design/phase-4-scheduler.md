# Phase 4 design: planning, scheduler and router

Status: **revised after owner review on 2026-12-08; plan to follow.** No code has been written.
The owner chose the approach and four decisions (D-030 to D-034), accepted the six builder
choices (D-035) and asked for two clarifications (D-036, D-037), all included. SAFETY.md stays normative, and the isolation
gate still blocks live providers and personal data.

## Intent
TALOS takes a validated plan of tasks with dependencies and runs it, using fake workers only.
Independent branches run in parallel within capacity. Each task goes to a destination chosen
by fixed rules, and every reason is recorded. After a restart TALOS can say which tasks
finished, which are waiting and why, and which were interrupted and need the owner.

## Scope
**In:**
- Trusted plans and their validation.
- Storing a whole plan in one step.
- Readiness and waiting reasons.
- A deterministic router.
- An asyncio scheduler with wake-ups.
- Building each dispatch from stored task content.
- Durable cancellation and its propagation.
- Destination pauses and cooldowns.
- Fair ordering.
- Owner retry, abandon and cancel.

**Out:**
- Model-based goal decomposition, until after the isolation gate (D-031).
- Automatic retries (D-030).
- Verification (Phase 5) and review approvals (Phase 6).
- Any command that starts the scheduler (D-033).
- Real adapters.
- The dashboard preview, proposed separately in `dashboard-preview.md`.

**Anti-goals.** The phase has failed, even with passing tests, if any of these happens:
- One task gets two attempts from two wake-ups.
- Anything is retried without the owner.
- Local-only or unlabelled work reaches a cloud destination.
- A dispatch carries text that did not come from the stored task or the exact dependency
  drafts it references, or carries a label lower than the stored one.
- A waiting task holds a worker slot.
- Cancellation is shown as finished while a worker may still run.
- A pending or waiting task has no recorded reason.

## Owner decisions
| # | Question | Choice |
|---|---|---|
| D-030 | Failed and interrupted tasks | No automatic retry. Owner commands retry or abandon them. A retry is a new attempt with its own authorization: a spent single-use grant must be granted again. |
| D-031 | Where plans come from | Trusted code and tests only, validated before anything is stored. |
| D-032 | Destination denies disclosure | The task waits for approval: its attempt is unused and it holds no slot. A grant change wakes the scheduler. No fallback from local-only to cloud. |
| D-033 | How the scheduler is started | A library exercised by tests with trusted plans and fake workers. |
| D-034 | Approach | SQLite drives the scheduler. Task state and routing decisions are durable; worker handles, timers and wake-up signals stay in memory. |
| D-035 | The six builder choices | Accepted: no reroute when busy, recording the destination waited for; failed tasks block purging until resolved or abandoned; aging of one point per 10 minutes up to 9, with `ready_since` kept across restarts and capacity waits; the pause rules, with a rate limit that reports no delay pausing until the owner clears it; vault inputs deferred; the table rebuild with foreign keys off outside the transaction, checked before commit and restored on success or failure. |
| D-036 | Routing on inputs | Route on the label derived from every dispatch item, including dependency drafts. `awaiting_approval` only when a grant can resolve the denial; floors and scope failures are `policy_blocked`. The instruction and criteria count toward the 32-item limit. |
| D-037 | Cancellation and cleanup | Shown separately: Cancelling, Cancelled, and Cancelled · destination held while the destination is held, also after a restart. Whichever of completion and interruption commits first wins. Propagation keeps completed drafts and attempt history. |

## Approaches
| Approach | Trade-off | Outcome |
|---|---|---|
| A. The database drives one scheduler loop | Every state change is durable and legal; more writes | **Chosen** (D-034) |
| B. In-memory task runner, the database records attempts only | Smaller, but a restart loses waiting and cancelled states | Rejected |
| C. Worker pool claiming tasks from the database | Pays off only with several processes; TALOS allows one | Rejected |

## Parts
| Part | Responsibility |
|---|---|
| `atlas/plan.py` | The trusted plan model and its validation; nothing else |
| `memory/plans.py` | Stores a validated plan in one transaction; owner retry, abandon and cancel |
| `memory/migrations/0002_scheduling.sql` | New columns, states and tables (below) |
| `nexus/router.py` | A pure function from task facts and destination state to a choice or a waiting reason |
| `nexus/readiness.py` | Computes each pending task's waiting reason from stored state |
| `nexus/scheduler.py` | The asyncio loop: wake-ups, ordering, launching, cancellation |
| `nexus/requests.py` | Builds a `DispatchRequest` from stored content only |

`atlas` and `nexus` depend on interfaces and on `memory` records. They never import
`sqlite3`, and `sentinel` and `forge` still do not import `memory`.

## Plans
A plan is built by trusted code. It contains:
- **The goal:** owner, domain, priority, label, text, and its permitted scope domains.
- **The tasks:** each has a local key, a role, a label, requirements, acceptance criteria and
  an attempt budget.
- **Dependencies:** the tasks this one waits for, by key.
- **Inputs:** which of those dependencies' drafts are sent with it.

Validation happens before anything is stored, and any failure rejects the whole plan:
- Keys are unique.
- Roles are from a closed set declared in trusted code.
- Every dependency and input exists in the same plan, and every input is also a dependency.
- There are no cycles.
- Every label is in the registry and not `SECRET`.
- Task label domains lie within the goal's scope.
- There are at most 32 tasks, and at most 30 inputs per task. A dispatch holds at most 32
  items: the instruction, the acceptance criteria and the inputs.

The goal and all its tasks are stored in one transaction.

## States
Phase 3 task states stay, and `abandoned` is added. Readiness is not stored as a state: it is
recomputed.

| State | Meaning |
|---|---|
| `pending` | No attempt in progress. It has a waiting reason, or is ready |
| `running` | An attempt has been committed. `cancel_requested_at` set means "cancelling" |
| `draft_ready` | A draft exists. That does not mean the draft is correct |
| `failed` | The attempt finished unsuccessfully. Waits for the owner |
| `interrupted` | The attempt may or may not have run. Waits for the owner |
| `cancelled` | Ended by cancellation |
| `abandoned` | Ended by the owner after a failure or interruption |

**Waiting reasons** form a closed set, stored on pending tasks and recomputed after a restart:
- `dependencies`: a needed dependency has not produced its draft.
- `dependency_unresolved`: a dependency failed or was interrupted and waits for the owner.
- `content_damaged`: the task's own text or an input draft is missing or altered. It is
  reported, never skipped, and only the owner can resolve it.
- Any other database or state error stops the scheduler and is raised to its caller.
- `awaiting_approval`: Sentinel's last denial is one a grant can resolve (a standing or
  single-use grant is required). The waiting destination is recorded (D-032).
- `policy_blocked`: a denial no grant can resolve, such as a locality floor, an
  out-of-scope domain or an unknown label. Only the owner can resolve it, by cancelling or
  abandoning the task.
- `input_too_large`: the instruction, criteria and input drafts together exceed the
  dispatcher's 1 MiB input limit. Only the owner can resolve it.
- `no_destination`: no destination is eligible for the task's role and effective label.
- `destination_paused`: the chosen destination is cooling down or paused. The destination is
  recorded.
- `capacity`: the chosen destination has no free slot. The destination is recorded (D-035).

A task with no reason is ready. `wait_destination` holds the destination for the three
reasons that name one.

**`ready_since`** is set when a task first becomes eligible, meaning every dependency has
its draft. Waiting for capacity, a paused destination or approval does not reset it, and
neither does a restart. An owner retry sets it anew. Cancellation and the end of the task
clear it.

## Readiness and recovery
- A task is ready when every dependency is `draft_ready`, every input draft is present and
  intact, and it is not waiting for approval, blocked by policy or too large.
- After a restart, Phase 3 reconciliation runs first. Each attempt left running becomes
  interrupted. If cancellation had been requested, the task becomes `cancelled` instead,
  because the owner had already asked. The attempt record stays interrupted.
- Readiness and waiting reasons are then recomputed from stored rows. Interrupted and failed
  tasks wait for the owner. Nothing is retried.

## Building a dispatch
`nexus/requests.py` reads only stored content:
- **Instruction:** the task's requirements, with the task's stored label.
- **Context:** the acceptance criteria with the task label, then each input draft in plan
  order with its stored artifact label. Labels are kept exactly as stored.
- **Scope:** the goal's scope domains.
- **Purpose:** `execution`.
- **Task:** the task id.

A missing or altered content file blocks the task. Sentinel still judges every item
immediately before the call, and the output label is derived from all items, as today.

Vault files as inputs need an input list stored as a content file, not as database text, so
that paths never reach the database. Phase 4 supports plans with stored text and dependency
drafts only. Vault inputs are deferred.

## Routing
The router is a pure function and does not consult grants. It routes on the task's
**effective label**: the label derived from every item the dispatch would carry. Those items
are the instruction and the criteria, both under the task label, plus every input draft
under its stored artifact label. This uses the same rule the dispatcher uses for the output
label. A public task that depends on a `RESTRICTED` draft therefore routes as restricted, and
only to a local destination. The scope check uses the effective label's domains. Steps:
1. Start from destinations registered in trusted wiring that are enabled processors with the
   task's role among their declared capabilities. Capabilities are declared with the
   providers in trusted wiring and passed to the scheduler, never read from configuration
   or from a provider.
2. Apply locality floors to the effective label: restricted or unlabelled work goes only to
   local processors. `SECRET` is never stored. If the effective domains fall outside the
   goal's scope, the task waits with `policy_blocked`.
3. Exclude destinations that are paused or cooling down.
4. Pick the first remaining destination in the trusted preference order, then by id.

**Busy and held destinations are not skipped.** If the chosen destination has no free slot,
the task waits with reason `capacity` instead of moving to another destination. Routing then
depends on durable state only, not on momentary load. If no destination is eligible, the
task waits with `no_destination`.

Each decision is appended to `route_decisions`: the task, a sequence number, time, the chosen
destination or none, and a closed reason (`chosen`, `no_destination`, `destination_paused`,
`capacity`, `awaiting_approval`). A repeat of the same decision for the same task is not
appended again. When Sentinel denies at dispatch, the decision's reason code decides the
wait:
- `standing_grant_required` or `exact_grant_required` leaves the task in
  `awaiting_approval` on that destination (D-032).
- Every other denial leaves it in `policy_blocked`.

In both cases the decision is already recorded by the journal, and the attempt is unused.
Only a grant change or an owner decision clears `awaiting_approval`, and only an owner
decision clears `policy_blocked`. Other wake-ups leave the task waiting, so a denied task is
not checked again and again. A dispatch the dispatcher rejects as too large leaves the task
in `input_too_large` and records nothing.

**Destination pauses** live in `destination_states`:
- `rate_limited` with a reported retry delay cools the destination until then. With no
  delay, the delay stays unknown and the destination is paused until the owner clears it.
- `unavailable` cools it for a fixed 5 minutes.
- `auth_error` pauses it until the owner clears it.

The attempt that saw the error has ended `failed` and waits for the owner. When a cooldown
ends, a timer wakes the scheduler so other waiting tasks can go to that destination. It
never retries the failed attempt. A run reported `unavailable` may have run, so it is never
retried automatically.

## Scheduler
- **One loop.** The scheduler runs one asyncio loop. It sleeps until woken, then:
  1. Recompute readiness.
  2. Order ready tasks.
  3. Route each one.
  4. Start a dispatch for each routed task whose destination has a free slot.
- **No double launch, enforced three ways:**
  1. The single loop starts launches one at a time.
  2. An in-memory set of in-flight task ids is checked before each launch.
  3. The journal's `begin` moves a task from `pending` to `running` in its own committed
     transaction and refuses any task that is not pending.

  A second launch therefore fails before any decision or spend. A test drives two
  simultaneous wake-ups and checks there is exactly one attempt.
- **Busy.** If the dispatcher returns `busy`, the task stays pending with reason `capacity`
  on that destination. Nothing was read or spent, and `ready_since` is kept.
- **Fairness.** Ready tasks are ordered by effective priority, then by when they became
  ready, then by id. Effective priority is the goal priority plus one point for every 10
  minutes a task has been ready, capped at 9. An old low-priority task therefore cannot wait
  forever behind a stream of new high-priority ones.
- **Wake-ups.** In-memory signals with the cause attached:
  - an attempt ends;
  - cancellation is requested;
  - an owner decision;
  - a grant is added or revoked (the caller notifies the scheduler);
  - a capacity slot is released (a limiter callback);
  - a timer fires at the earliest cooldown end.

  There is no polling.
- **Stopping.** The scheduler cancels its in-flight dispatches and waits for their cleanup.
  The Phase 2 cleanup rules apply unchanged: a run without cleanup evidence keeps its
  destination held.

## Cancellation
Cancellation and worker cleanup are two separate facts, and both are shown (D-037).

- **Requested.** Cancelling a task records `cancel_requested_at` in the database first.
  - A pending task becomes `cancelled` at once, whatever it was waiting for.
  - A running task is shown as **Cancelling**: its dispatch coroutine is cancelled, and it
    stays running until the dispatcher returns.
- **Settled.** When the dispatch returns, the attempt is saved `interrupted` (P1), because it
  may have reached the worker. The task becomes `cancelled`. A restart settles it the same
  way: reconciliation marks the attempt interrupted, and a task with a cancellation request
  becomes `cancelled`.
- **Cleanup.** Separately, the attempt's destination is either free or held by a run whose
  cleanup Phase 2 could not confirm. A cancelled task whose last attempt went to a held
  destination is shown as **Cancelled · destination held**. After a restart the same rule
  applies, from the run records that Phase 2 keeps on disk. The hold lasts until the owner
  releases the run. "Cancelled" alone never claims that the worker has exited.
  The link is by destination: Phase 2 run records are not tied to attempts. With the default
  of one run per destination, a held destination means this attempt's run or one before it.
- **Completion and cancellation racing.** The journal makes finishing and interrupting
  exclusive, so whichever commits first wins:
  - If the outcome committed first, the task keeps it (`draft_ready` or `failed`), its draft
    and attempt history are kept, and the late request is recorded as the task event
    `cancel_after_completion`.
  - If the interruption committed first, the task is `cancelled`, and a late outcome is
    refused, as in Phase 3.
- **Propagation.** Cancelling a goal or a task also cancels every unfinished task that
  depends on it, directly or indirectly, including in a race the task itself won. Abandoning a
  task does the same to its dependents. Each cascaded task records why. Propagation never
  changes a task that has already ended and never removes drafts, attempts, decisions or
  events.

## Owner commands
These run as library calls, and as commands that require TALOS to be stopped, like Phase 3.
- `task retry <id>`, for a failed or interrupted task: the task returns to `pending` with
  one more attempt in its budget (at most 10). The next attempt needs a fresh disclosure
  check.
- `task abandon <id>`: the task becomes `abandoned`, and its dependents are cancelled.
- `task cancel <id>` and `goal cancel <id>`.
- `destination clear <id>`: removes an `auth_error` pause.

Retention changes: a goal has ended only when every task is `draft_ready`, `cancelled` or
`abandoned`. Failed tasks now wait for the owner, like interrupted ones, so their goals are
kept. This tightens P3 from Phase 3.

## Data (migration 0002)
SQLite cannot change a `CHECK` in place, so the `tasks` table is rebuilt (D-035). The
migration runner gains a mode for this migration:
1. Switch foreign-key enforcement off before opening the transaction, since SQLite ignores
   the switch inside one.
2. Run the migration in one transaction.
3. Run the foreign-key check before committing, and refuse to commit on any finding.
4. Switch enforcement back on, whether the migration succeeded or failed.

A failure leaves the database unchanged. Upgrade and rollback are tested on a database
holding populated Phase 3 state.

| Change | Holds |
|---|---|
| `tasks` | adds `abandoned`, `wait_reason NULL` (closed set), `wait_destination NAME NULL`, `ready_since TIME NULL`, `cancel_requested_at TIME NULL` |
| `goals` | adds `scope NAMES` |
| `task_inputs` | task, dependency, position: the dependency drafts it sends |
| `route_decisions` | task, sequence, time, destination or null, closed reason |
| `destination_states` | destination, `cooling` or `paused`, until (null when paused), closed reason, changed time |
| `task_events` | task, sequence, time, closed kind (`cancel_requested`, `cancelled_by_dependency`, `cancel_after_completion`, `retried`, `abandoned`, `cleared`) |

As in Phase 3, rows hold ids, closed values, times, digests and counts only.

## Risks this adds
- **Grant changes from elsewhere.** A grant changed by another process is not noticed: there
  is one process, and grant changes made through owner commands happen while TALOS is
  stopped.
- **Fairness is approximate.** It is bounded by the aging rate, not exact.
- **Cleanup is linked by destination.** Phase 2 run records are not tied to attempts, so
  "destination held" means the attempt's destination is held, not that this exact worker
  is known to be alive.
- **No reroute on load.** Not moving work when the chosen destination is busy keeps routing
  predictable, but a task can wait while another eligible destination sits idle.
- **Writes block the loop.** Database writes briefly block the event loop, as in Phase 3.
- **No live use.** Nothing here makes live use safe. The isolation gate still governs it.

## Testing
Trusted plans and fake workers only.

| Area | Cases |
|---|---|
| Plans | valid; cycle; missing or foreign dependency; input not a dependency; unknown role; out-of-scope domain; `SECRET`; more than 32 tasks or 30 inputs; one invalid task stores nothing |
| Ordering | dependency order; parallel independent branches; drafts passed only as declared inputs, with labels kept |
| Readiness | each waiting reason with its destination; recomputed after restart; interrupted and failed wait for the owner; combined input over 1 MiB gives `input_too_large` |
| Routing | a public task with a `RESTRICTED` or unlabelled input draft routes only to a local destination; floors; capability; pause and cooldown; preference and tie order; no reroute on busy; local-only never cloud |
| Launch | two simultaneous wake-ups give one attempt; busy leaves the task waiting and spends nothing |
| Approval | grant-resolvable denial waits as `awaiting_approval` and a grant wakes and dispatches it; a floor or scope denial waits as `policy_blocked` and a grant does not wake it; neither uses the attempt |
| Cancellation | pending and waiting; running (Cancelling, then Cancelled); Cancelled · destination held while held, also after a restart; completion winning the race keeps its draft and records `cancel_after_completion`; interruption winning refuses a late outcome; propagation leaves ended tasks, drafts and attempts untouched |
| Owner | retry (new attempt, fresh check); abandon cascades; budget limit; clear a pause |
| Unavailable | five-minute cooldown, then waiting tasks resume on the timer without retrying the failed attempt; rate limit with and without a delay; `auth_error` until cleared; other destinations unaffected |
| Fairness | under sustained high-priority load an older eligible low-priority task wins a slot within the aging bound; `ready_since` survives a restart and capacity waits |
| Migration | upgrade from populated Phase 3 state; a failure midway leaves it unchanged and enforcement restored; foreign-key findings refuse the commit |
| Restart | crash while running, cancelling and waiting; state recomputed; nothing retried |

No new dependencies. Developed on macOS; **Ubuntu remains unverified**.

## Acceptance
| PHASES.md criterion | Evidence |
|---|---|
| Parallel independent branches, dependency ordering | Ordering tests |
| Cycle rejection | Plan validation tests |
| Cancellation propagation | Cancellation tests |
| Unavailable-provider pause | Routing and unavailable tests |
| Fair scheduling | Fairness test |
| Classification and destination enforced before planning and dispatch; no local-only cloud fallback | Plan label checks, router floors, Sentinel at dispatch |

## Left to the builder
- Exact names and module boundaries within `atlas` and `nexus`.
- The SQL for the table rebuild.
- How the in-memory wake signal is built.
- The test helpers.
