# Decision record

History and rationale. SAFETY.md and ARCHITECTURE.md state the current rules; this file
says why. Add new entries at the end and mark superseded ones instead of rewriting them.

## Owner-approved, 2026-11-28 (Phase 0)

| ID | Decision | Rationale |
|---|---|---|
| D-001 | Disclosure rules are typed code (option A), applied by a pure function. | Exhaustively testable; a configuration mistake cannot open a disclosure path. Rejected: rules in TOML, external policy engine. |
| D-002 | Configuration cannot loosen safety floors. | Policy files are writable by the same user and must not be a way around the rules. |
| D-003 | Classification is a closed enum. Missing means RESTRICTED; unknown is denied everywhere. | A typo must never become permission. |
| D-004 | Domains and categories are validated registries from configuration; unregistered values are denied. Purposes are a closed enum. | Domains and categories grow with use; purposes change only with code. |
| D-005 | Domain (where data lives), category (what it is), purpose (why it is sent) and classification (which rules apply) are separate. Every content item carries a label. | The specification used "data category" without defining it, and only Goal had a classification. |
| D-006 | INTERNAL needs a standing grant scoped to one domain, category, purpose, destination and expiry. | Resolves "approved categories" against "approval binds exact content": ordinary data gets narrow, expiring, reusable approval. |
| D-007 | CONFIDENTIAL needs a single-use grant with the same scope plus the exact content digest. | Per-disclosure approval; altered content invalidates it. |
| D-008 | Telegram receives PUBLIC content only. No grant overrides this. Any later exception must be explicit and user-controlled. | Bot chats are not end-to-end encrypted. |
| D-009 | Disclosure authorization, human review of recommendations and external action authorization are three separate types. | Approval of one must never imply another. |
| D-010 | No live provider calls until appropriate isolation and privacy controls are implemented and tested. | Replaces the Phase 1 opt-in smoke tests, which preceded the Phase 2 isolation work. |
| D-011 | Phase 0 path validation is documented as a layout check, not process isolation. | It stops no process running as the same user. |
| D-012 | `sentinel` decides; `vault` is the only reader and delivers only what Sentinel allows. | Removes the overlap between the two modules. |
| D-013 | `.env.example` holds only `TALOS_CONFIG`; `.env` files are ignored by Git and not loaded. | Avoids inviting secrets into the checkout. |
| D-014 | A single-use grant covers one item occurrence. Identical items each need their own grant, and the gateway refuses a repeated path. Refines D-007. | One approval must not hand over the approved bytes more than once. Rejected: one grant per transfer. |

## Implementation choices made during Phase 0 (accepted with sign-off, 2026-11-29)

| ID | Choice | Rationale |
|---|---|---|
| I-001 | Configuration cannot define destinations. They are wired in code, and none are wired in the application yet. | A config entry could otherwise label a cloud service "local". |
| I-002 | An item with several domains or categories needs a grant for every (domain, category) pair. | Conservative for derived content. |
| I-003 | Grants live in memory only. | A restart discards approvals (fails closed). Persistence is Phase 3. |
| I-004 | A single-use grant is spent when authorized, even if delivery then fails. Revoked or spent ids cannot be reused. | Prevents replay and double spending. |
| I-005 | PUBLIC content may go to Telegram for any purpose. | Matches the approved table. |
| I-006 | No manifest file format: the vault manifest is passed in by code. Unlisted files cannot be read. | A format is needed only once an interface loads real manifests. |
| I-007 | Limits: 1 MiB per file, 32 files per delivery, 64 KiB config. Hidden paths, hard links, non-regular files and other filesystems are refused. | Small, bounded attack surface. |
| I-008 | A vault repository is refused if its config has any remote, URL rewrite or include. | Conservative text check without running Git against private data. |
| I-009 | The configured code root must contain the running package. | Stops a configuration from naming a decoy checkout. |
| I-010 | The configuration file must be owner-only and inside the config root. | Protects the file that declares the roots and registries. |
| I-011 | Dependencies: Pydantic (runtime); pytest, ruff, mypy (development); hatchling (build). The secret scan and network guard use the standard library. | Minimal supply chain, pinned in `uv.lock`. |

## Owner-approved, 2026-11-29 (Phase 1)

| ID | Decision | Rationale |
|---|---|---|
| D-015 | `sentinel` decides; `vault` only reads; the dispatcher in `forge` is the one route to a provider. Supersedes D-012. | One check immediately before the call, covering every kind of content. Rejected: asynchronous vault delivery; approval envelopes. |
| D-016 | A single-use grant is spent once the call is authorized, even if the deadline passes or the provider fails. Nothing is spent when no provider is wired or validation or policy denies. No availability check beforehand. Keeps I-004. | A later attempt needs a fresh check and, for confidential content, a new grant. |
| D-017 | The owner chooses and changes sensitivity through a trusted interface once one exists. Provider output inherits the highest input sensitivity. | Neither a model nor a provider may lower a label. |

## Implementation choices made during Phase 1 (accepted with sign-off, 2026-11-30)

| ID | Choice | Rationale |
|---|---|---|
| I-012 | An empty instruction is refused before authorization. | A call without a task would only spend approvals. |
| I-013 | The draft's label is fixed before the call and providers receive copies of every item. | Shared objects let adapter code lower draft and vault labels. |
| I-014 | A `CancelledError` a provider raises without a caller cancellation is `provider_error`. | A failing provider must not take the caller down. |
| I-015 | Other non-`Exception` errors from a provider (for example `SystemExit`) propagate. | They are process signals. |
| I-016 | Events beyond the limit of 100 are counted with invalid ones in `dropped_events`. | One simple counter. |

## Owner-approved, 2026-11-30 (Phase 2 design)

| ID | Decision | Rationale |
|---|---|---|
| D-018 | Operating system isolation moves out of Phase 2 into a named isolation gate that blocks live use. Real provider calls, including smoke tests, and personal data stay disabled until OS isolation, filesystem and egress restrictions, credential handling and the privacy gates are demonstrated on the target host and the owner approves. | Fake-only execution can be built and tested first without loosening what live use requires. |
| D-019 | Capacity is restored only on evidence of cleanup. Otherwise the destination is disabled and its slot retained. A restart is not evidence. The guarantee covers cooperative fake workers that stay in their process group. | An old worker may still be running. |
| D-020 | With no free capacity the dispatcher returns `busy` before reading content or spending a grant. | No approval is spent or goes stale while waiting. |
| D-021 | Phase 2 is developed on macOS. Ubuntu remains unverified. | No target host is available yet. |
| D-022 | TALOS sends no signal after supervisor loss or an invalid report; it closes the control pipe and holds the run. Only the supervisor signals, and only its own group while the leader is uncollected. | A recorded group id may belong to an unrelated process, and a probe cannot prove otherwise. |
| D-023 | The launcher gate, the on-disk run ledger, release without an override, and owner release after any TALOS crash are accepted. | Reviewed with the plan. |

## Implementation choices made during Phase 2 (accepted with sign-off, 2026-12-01)

| ID | Choice | Rationale |
|---|---|---|
| I-017 | The executor starts the supervisor with `subprocess.Popen` and collects it by polling; leftover supervisors stay referenced. | Closing an asyncio transport kills a running child, against D-022. |
| I-018 | Pipes are non-blocking descriptors watched on the event loop. | They can always be closed, and a fast writer cannot starve the loop. |
| I-019 | The supervisor treats `SIGINT` and `SIGHUP` like `SIGTERM`, and signals nothing after collecting the leader, even on an internal failure. | Cleanup on any ordinary stop; never signal a reusable id. |
| I-020 | An unconfirmed run is `provider_error` even if the program succeeded, and its output is discarded. A deadline still reports `timeout`, with `destination_held`. | Fail closed and make the hold visible. |
| I-021 | If a record cannot be saved before go, the run is stopped without running the program. | The group of a running program is always recorded. |
| I-022 | `runs list` exits 1 when any record is unreadable. Unreadable records and `released` records without a group id have no release command. | No override (D-023). |

## Owner-approved, 2026-12-01 (Phase 3 design)

| ID | Decision | Rationale |
|---|---|---|
| D-024 | Unused disclosure grants survive a restart; spending is committed before the call. Supersedes I-003. | Phase 6 needs approvals that survive. The database becomes a source of permission, acceptable only while the isolation gate blocks live use. |
| D-025 | Task text and drafts are private files named by digest; the database holds metadata only. | Content can be removed separately and does not linger in database pages. |
| D-026 | Content is kept 30 days and history 180 days after a goal ends, removed only by an owner command. Unfinished goals and grant ids are kept. | Nothing disappears on its own, and ids cannot be reused. |
| D-027 | Only tables Phase 3 writes are created; verification and review approval tables arrive with their phases. | Their rules are not designed yet. |
| D-028 | The grant store and the dispatch journal must share one database; the dispatcher refuses any other wiring. | Spending a grant and recording the attempt must commit together. |
| D-029 | If saving an outcome fails, the attempt stays `calling` and the grant stays spent; restart reconciliation marks it interrupted. No draft is returned. | A failed save must not look like a clean result or free a grant. |

## Implementation choices made during Phase 3 (accepted with sign-off, 2026-12-08)

| ID | Choice | Rationale |
|---|---|---|
| I-023 | The deadline is read after the attempt is committed. The Phase 2 test that expected a timeout when authorization used the whole deadline now expects the call to go ahead. | The design says so; a slow commit must not leave a spent grant with no call. The caller's timeout no longer bounds authorization time. |
| I-024 | Grants and the journal each expose `binding`; the dispatcher raises `DispatchError` unless both are the same database. | Enforces D-028 at construction instead of by convention. |
| I-025 | `begin` refuses a task that is unknown, not pending, out of attempts or whose content is missing or altered before it asks for a decision. | Nothing is spent for work that cannot run. |
| I-026 | Startup removes unfinished and unreferenced content files, then marks every `calling` attempt and every `running` task interrupted in one transaction. Damaged content is reported, never deleted. | A crash leaves orphans; a damaged file may be the only evidence. |
| I-027 | Purge marks content removed before deleting files and reports the files it deleted. Rerunning after a failure completes it. | Interrupted purges never show as damage. |
| I-028 | `state check` opens without creating or migrating anything, reports pending migrations without treating them as a failure, and exits 1 on integrity problems or damaged content. The other state commands migrate and reconcile first. | A check must be safe on any state. |
| I-029 | The in-memory grant store refuses a repeated id in one `consume` call instead of failing halfway. | Found by the new all-or-nothing test; the durable store behaves the same. |
| I-030 | `make_request` in tests creates a fresh pending task when none is given, in a module-level active test database. | Existing dispatcher tests keep their shape. |
| I-031 | A marker file `memory/initialized`, written after the first migration commits, makes a missing, emptied or table-less database a refusal instead of a fresh start. | The final review showed a deleted database was silently replaced when no content files remained, which would let a spent grant id be used again. |
| I-032 | The journal's `begin` and `finish` open an outermost transaction and refuse to join an open one. | Owner review: a caller's outer transaction could otherwise roll back an attempt record and grant spend after the provider ran. |
| I-033 | `state check` opens read-only: a cleanly closed database is read as immutable, with no sidecar files; one with a log left by an unclean stop is read read-only, and SQLite may update its existing shared-memory index. The journal mode is never changed. | Owner review: inspection must not change the database. |

## Owner-approved, 2026-12-08 (Phase 4 design choices)

| ID | Decision | Rationale |
|---|---|---|
| D-030 | No automatic retry. Owner commands retry or abandon failed and interrupted tasks; a retry is a new attempt with its own authorization. | The ambiguous slow start means a failed run may have read its input. |
| D-031 | Plans come from trusted code and tests only, validated before storage. Model-based decomposition waits for the isolation gate. | It needs a live provider to mean anything. |
| D-032 | A destination that denies disclosure leaves the task waiting for approval, with its attempt unused and no slot held; a grant change wakes the scheduler. No local-only to cloud fallback. | Missing permission is not a failure. |
| D-033 | The scheduler is a library exercised by tests; no command starts it. | No real interface or adapter exists yet. |
| D-034 | SQLite drives the scheduler: task state and routing decisions are durable; worker handles, timers and wake-up signals stay in memory. | A restart must show what finished, what waits and why, and what was interrupted. |
| D-035 | Accepted builder choices: no reroute when busy (the waited-for destination is recorded); failed tasks block purging until resolved or abandoned; aging of one point per 10 minutes up to 9, `ready_since` kept across restarts and capacity waits; 5-minute cooldown for `unavailable`, the reported delay for rate limits, owner clearance for `auth_error` and for a rate limit with no delay, a cooldown end wakes waiting tasks but never retries; vault inputs deferred; the tasks table rebuild with foreign keys off outside the transaction, checked before commit and restored on success or failure, tested on populated Phase 3 state. | Owner review of the Phase 4 draft. |
| D-036 | Routing uses the label derived from every dispatch item, including dependency drafts; `awaiting_approval` only when a grant can resolve the denial, `policy_blocked` for floors and scope; the instruction and criteria count toward the 32-item limit. | A public task can depend on a restricted draft. |
| D-037 | Cancellation and cleanup are shown separately (Cancelling, Cancelled, Cancelled · destination held while the destination is held, also after restart); whichever of completion and interruption commits first wins; propagation keeps completed drafts and attempt history. A self-contained HTML replay of a synthetic run is approved as a separate follow-up. | Settling a task must not claim the worker has exited. |
| D-038 | Plan review: database and content errors are reported, never skipped (damaged content is the waiting reason `content_damaged`; any other state error stops the scheduler and is raised). The status reads "Cancelled · destination held" because cleanup is tracked per destination, not per attempt. | Owner review of the Phase 4 plan, 2026-12-09. |

## Implementation choices made during Phase 4 (accepted with sign-off, 2026-12-10)

| ID | Choice | Rationale |
|---|---|---|
| I-034 | `Plan.goal` is `atlas.plan.PlannedGoal`, a copy of the memory `Goal` fields. | `atlas` may not import `memory`. |
| I-035 | `goals.scope` may be empty only for rows from before Phase 4; such goals' tasks are `policy_blocked`. | A Phase 3 goal has no declared scope to check against. |
| I-036 | Cancellation and abandonment return the tasks now cancelled and the running ones still being stopped; cancelling a failed or interrupted task ends it as cancelled. | The scheduler must stop running workers; cancelling is an owner decision. |
| I-037 | Task facts carry whether the task's own text and each input draft are intact, so readiness stays a pure function. Content that fails between that check and the read is a fault. | Damage is reported as `content_damaged`; everything else stops the scheduler (D-038). |
| I-038 | Only `awaiting_approval`, `policy_blocked` and `input_too_large` persist across cycles; the other reasons are recomputed every cycle. | Capacity, pauses and dependencies change on their own. |
| I-039 | The capacity limiter gains a release callback and `has_room`; the scheduler counts launched attempts that have not yet reserved a slot. | One cycle must not launch more than capacity allows, and a freed slot is a wake-up. |
| I-040 | `run_until_idle` does not wait for timers (tests advance the clock and wake the scheduler); `run` arms a real timer at the earliest cooldown end. | Deterministic tests without sleeping. |
| I-041 | Revised after owner review: clearing a destination removes the active pause and records who cleared it, when, and what the pause was (state, reason, start) in `destination_clearances` (migration 0003). | The plan asked for a clearance record. |
| I-042 | A pause that needs the owner is never replaced by a later cooldown or pause, and overlapping cooldowns keep the later end. | Attempts running side by side at one destination can report in any order. |
| I-043 | Cancelling the coroutine that runs the scheduler cancels and awaits every in-flight attempt before the cancellation propagates. | A scheduler must never exit with workers still running. |
| I-044 | Plan validation refuses an empty instruction and goal, requirement or criteria text that is not UTF-8, before anything is stored. | Malformed trusted text would otherwise stop the scheduler at dispatch. |

## Owner-approved, 2026-12-10 (Phase 5 direction)

| ID | Decision | Rationale |
|---|---|---|
| D-039 | The owner controls whether a draft gets a second reviewer. Review levels per goal or task: `none`, `checks`, `independent`, `independent_and_owner`. Only the owner's plan or configuration sets the level; model output can never lower it. A draft that was not independently reviewed is marked as such and never shown as verified. Consequential work still requires the owner's own review. | Not every task needs a second AI reviewer; the owner decides. |
| D-040 | A failed review sends the draft back to its writer automatically, at most 2 rounds, each a new attempt with its own disclosure check; then, or on an inconclusive verdict, the task waits for the owner. | A revision follows a finished attempt with a recorded verdict, unlike the unclear outcomes D-030 covers. |
| D-041 | Review runs as its own task in the plan, through the existing scheduler, router, grants and history. | Reuses waiting, cancellation, restart and the preview. |
| D-042 | Automatic checks are structure checks only; running code tests waits for the isolation gate. | Running code needs isolation. |
| D-043 | The default review level is `none`: no review unless the owner switches it on for a goal or task. | Owner choice, 2026-12-10. |

## Owner-approved, 2026-12-10 (planned routing upgrade)

| ID | Decision | Rationale |
|---|---|---|
| D-044 | Model choice is planned in three steps, built with the first real adapters after the isolation gate. 1: owner-written capability profiles per destination (strengths, capability tier, cost or allowance weight) and an owner-set effort level per goal or task (Quick, Standard, Deep); the router keeps its privacy floors first, then picks the best match deterministically. Public benchmarks may inform the profiles but never route on their own. 2: avoid destinations that are rate-limited, cooling down or near a limit the provider actually reported; unknown usage stays unknown. 3: later, adjust preferences from TALOS's own review outcomes per model and task kind (Phase 9 adaptive routing). No AI call classifies a task before the privacy check. | Public benchmarks do not measure the owner's tasks, automatic complexity estimation would disclose task text before routing, and subscription usage is often unknown. |

## Owner-approved, 2026-12-11 (Phase 5 design review)

The owner approved the review levels and the two-round revision limit, conditional on these rules.

| ID | Decision | Rationale |
|---|---|---|
| D-045 | Reviewer independence follows the draft's lineage: every vendor that contributed to the draft is excluded, including through upstream drafts it used at any depth and earlier versions of the same task. Each attempt records its vendor and its exact sources when it begins; unknown lineage fails closed. | A vendor must not review work it contributed through a dependency. |
| D-046 | A pass must cover every acceptance criterion: criteria get stable ids `c1..cN` when the plan is stored, the reviewer returns exactly one result per id, and a missing, duplicate or unknown id makes the reply malformed. A verdict is bound to the exact draft version (attempt id) and digest; a late reply for an older version is stale, even with identical bytes. | A partial or misdirected verdict must never verify a draft. |
| D-047 | Dependents wait for acceptance. Under `independent_and_owner` a passing review shows "Verified · awaiting your approval" and dependents keep waiting until Phase 6 supplies the approval. | Owner approval is part of acceptance at that level. |
| D-048 | Only a recorded failure (a failed structure check or a valid failing verdict) starts an automatic revision. A reviewer timeout, interruption, provider failure or malformed reply ends `review_incomplete` and waits for the owner without spending a round. Restarts keep the two-round cap, and one verdict starts at most one revision, enforced by unique constraints. | An unclear review outcome is not evidence that the draft is wrong. |

## Owner-approved, 2026-12-12 (Phase 5 plan)

The owner approved the Phase 5 plan and kept the corrections reviewer as a contributor: independence takes priority over reviewer availability, with no automatic exception.

| ID | Decision | Rationale |
|---|---|---|
| D-049 | Recording a review reply or a check result and applying its resulting state change (acceptance, owner wait, revision) happen in one transaction. | A crash must never strand a recorded failure without its revision. |
| D-050 | Review attempts record references to the exact drafts they receive: the reviewed draft and every input draft sent. | The disclosure history is complete even for attempts that produce no writer draft. |

## Implementation choices made during Phase 5 (accepted with sign-off, 2026-12-13)

| ID | Choice | Rationale |
|---|---|---|
| I-045 | `review_replies` records every ended review attempt once, including `no_reply` for an attempt that was interrupted or failed; `verifications` gains `created_at` for ordering. | The review step must be idempotent: an attempt already handled is never handled again. |
| I-046 | Retention purge keeps content still named by `tasks.checks_digest` and `verifications.corrections_digest`. | Otherwise the purge breaks a foreign key. |
| I-047 | An attempt's vendor is optional when it begins; a missing vendor is unknown lineage, which excludes every reviewer. The dispatcher always records it. | Older schemas and Phase 2 to 4 tests begin attempts without one; D-045 fails closed. |
| I-048 | The plan store writes the review columns (level, consequential, checks, criteria count) with an update in the same transaction that creates the task, and `Records.save_content` is public. | Keeps the Phase 3 task-creation path and its idempotence unchanged. |
| I-049 | One store call, `settle_review`, records a review's outcome and applies its result to the writer (D-049). A stale reply is recorded and changes no writer. | One transaction per ended review. |
| I-050 | A dependency at level `none` never counts as unverified, even before the review step records its verification. | D-043 accepts it at once; Phase 4 readiness stays unchanged. |
| I-051 | A damaged draft or damaged check specification ends `review_incomplete` without a verification; a damaged reviewer reply counts as malformed. | Damage is not evidence about the draft (D-048). |
| I-052 | The scheduler takes a `VerificationStore` and runs the review step at the start of every cycle, after expiring cooldowns; review tasks are routed with every contributing vendor excluded. | The step can run again after a crash, which keeps D-048 and D-049 under restarts. |
| I-053 | The fixed review instruction carries the review task's label, derived from everything the review sends; the writer's requirements and criteria keep the writer's label. | Every item is checked against the destination at its own level. |
| I-054 | A pending revision reads "Revising (round n of 2): <pending reason>"; a level-`none` draft reads "Draft ready · not reviewed" (Phase 4 read "Draft ready"). | The owner sees why a revision waits, and an unreviewed draft is never unmarked. |
| I-055 | The owner's `task retry` gives a draft that failed review, or got an inconclusive verdict, one owner revision (refused when the attempt ceiling of 10 is reached); it reruns a review whose reply was unusable; anything else is the Phase 4 retry. None of them spends an automatic round. | One command for every owner wait, routed by stored state. |
| I-056 | The preview's "unavailable reviewer" case is a restricted draft written locally, which no other local vendor may review. | Deterministic, and it shows the fail-closed wait. |
| I-057 | After the owner cancels a writer or its goal, no automatic review or revision starts for it: cancelling a goal also records the request on finished drafts still on their way to acceptance, and the result that would have started one becomes `review_incomplete` in the same transaction. An owner revision may still follow. | Final review: a cancel must stop every new disclosure. |
| I-058 | `task abandon` also ends a draft waiting for the owner's decision (`review_failed`, `review_inconclusive`, `review_incomplete`) and cancels its dependents. | Every owner wait needs a way out. |
| I-059 | A checked or reviewed task may plan at most 8 attempts, so both automatic rounds fit under the ceiling of 10. | Otherwise a generous budget silently disables revisions. |
| I-060 | A writer whose review task waits on the owner reads "Under review: <reason>" (`awaiting_approval`, `policy_blocked`, `input_too_large`, `content_damaged`). | The owner must see that the review needs them. |
| I-061 | Owner fix: the latest revision of a task is the one that revised its highest attempt number, never the latest timestamp. | Attempts only grow, so a clock adjustment cannot select an older draft or older corrections. |
| I-062 | Owner fix: a stored check specification that cannot be decoded ends only its own task as `review_incomplete`, like a damaged draft (I-051); the scheduler continues. | One damaged specification must never stop the whole scheduler. |

## Owner-approved, 2026-12-13 (Phase 6 design and plan)

The owner chose a local drafts folder with Git checkpoints, approved the design and all 11 plan tasks, and required five refinements (F1 to F5 in `docs/design/phase-6-gate.md`).

| ID | Decision | Rationale |
|---|---|---|
| D-051 | Owner approval of a draft is bound to a request opened when the exact version is presented: it expires after 24 hours, needs a confirmation code from the version digest, is decided once, and is superseded by any newer version, cancellation or abandonment. Approval sets the draft accepted, so waiting dependents start on the next scheduler cycle. Draft approval and disclosure approval share nothing. | Approve exactly what was seen; stale, expired and replayed approvals fail. |
| D-052 | An owner edit is imported explicitly as a new version of origin `owner`. It goes through the task's normal review level with separate disclosure authorization, always ends waiting for the owner, never starts an automatic revision, and keeps no earlier verification or approval. | An edit is a new draft, not an approval. |
| D-053 | Editing is refused once a downstream work task has started an attempt, preserving the version it relied on. Review tasks are not downstream work and never block an edit (F1). | A dependent's input must not change under it. |
| D-054 | Rejection is a recorded, reversible decision: the task keeps waiting, and approving a rejected version needs a fresh presentation and request. | The owner can reconsider. |
| D-055 | Approving a draft whose review failed, was inconclusive or incomplete needs an explicit `--override-review`; the reason is shown and recorded permanently, and the draft is never described as verified (F2). | An override must be deliberate and visible. |
| D-056 | The draft workspace is a private folder per goal under the state root, a Git repository only where the owner authorizes checkpoints, never with a remote. The system `git` executable runs with a fixed argument list, an isolated environment, hooks disabled, and refusal of remotes, includes, filters and attribute files. Checkpoints commit the exact bytes in the content store through Git plumbing; a failed checkpoint is retried without creating a version (F4). | Editor and history access without trusting the working file or the repository configuration. |
| D-057 | Disclosure approval issues exactly the grants presented. Requests last 24 hours; grants default to 24 hours and last at most 30 days; approval fails once the proposed grants' expiry has passed (F5). | Show exactly what would be disclosed, to whom, for what purpose and until when. |
| D-058 | A goal waiting for the owner is never purged. Purging or deleting a goal's workspace removes its directory and Git history; the pending removal is recorded in the same transaction and retried on every start, so a crash never leaves a forgotten repository (F3). | Retention must cover historical copies. |

## Owner-approved, 2026-12-13 (Phase 7 revised design and plan)

The owner made Telegram the primary messaging interface (WhatsApp on hold), approved the
revised design and 12-task plan with three decisions and five refinements.

| ID | Decision | Rationale |
|---|---|---|
| D-059 | `talos serve` runs scheduler, Telegram poller, outbox sender and notifier in one process. Owner commands reach it through a private Unix domain socket at `<state>/runtime/control.sock` (directory 0700, socket 0600, peer uid checked, fixed validated request types, no network listener), compatible with a dedicated service account. | Review locally without stopping running work. |
| D-060 | Phase 7 runs simulated workers only: `sim-local`, `sim-cloud-1`, `sim-cloud-2` from three simulated vendors. Telegram transport and AI providers are configured independently; real providers stay disabled until the isolation gate. | Exercise the whole workflow with no provider. |
| D-061 | Telegram submissions carry an owner-configured label of INTERNAL or stricter; `confidential:` may raise it; `restricted:` and `secret:` are refused without storing content. | Never lower a label from a message; SAFETY.md keeps RESTRICTED off Telegram. |
| D-062 | Runtime files live in `<state>/runtime/`, never `<state>/runs/`, whose unexpected entries make the run ledger hold every destination (R1). | Restarts keep execution capacity. |
| D-063 | `talos telegram setup` takes the token by hidden prompt only and writes it to a 0600 file in the private config root, outside Git and state; the token never appears in arguments, environment, logs, exceptions or health. Live connectivity needs `transport = "bot-api"` and `serve --live-telegram`, and its first use is authorized separately (R2). | Keep the credential private and live use deliberate. |
| D-064 | Messaging tables hold structured records only: replies and notifications are template kinds with id, enum, count and time parameters, rendered at delivery; incoming text is never stored (R3). | No message or draft content at rest outside the content store. |
| D-065 | Telegram may approve or reject a draft only through an open, unexpired request for the current version whose local presentation completed: the presentation is written and flushed, then `presented_locally_at` is recorded. Interrupted or failed output leaves it unset. Overrides and disclosures stay local (R4). | Approve only what was actually seen. |
| D-066 | The Phase 8 contract (start command, runtime directory, health format, shutdown timing, backup exclusions, polling-offset restoration) is documented in `docs/design/phase-7-deployment-contract.md` (R5). | Phase 8 integrates against a fixed contract. |

## Implementation choices made during Phase 7 (accepted with sign-off, 2026-12-14)

| ID | Choice | Rationale |
|---|---|---|
| I-063 | An expected refusal rolls the update's effect back; a second transaction then commits the receipt, a refusal reply with a closed reason code (never an exception message) and the offset. An unexpected error is confirmed with a fixed error reply; a storage failure stops the service instead. | A bad command must not wedge polling, and no exception text reaches Telegram. |
| I-064 | Telegram replies are delivered at least once: a crash between sending and marking sent repeats one message. Callback answers are best effort and not outbox rows. | Losing a reply is worse than a rare duplicate. |
| I-065 | Owner-approved. The notifier samples task states every 2 seconds and compares them with the last announced state. A task that starts and finishes between two samples gets no "started" message, only its outcome. | Nexus must not import the interface; detection after a crash stays idempotent. |
| I-066 | The count of notifications held back for the hourly summary is kept in memory; a crash can undercount it, never lose an approval notice. | Approvals are re-detected from state. |
| I-067 | An attempt interrupted by a crash or forced stop leaves its task interrupted; `talos serve` never reruns it. The owner retries locally or from the control socket. | Prevents duplicate execution after crashes. |
| I-068 | Owner-approved. `/task` plans one writing task with the configured criteria and review level; splitting work into several tasks waits for model planning after the isolation gate (D-031). | Plans come only from trusted code. |
| I-069 | The Bot API transport refuses to poll while a webhook is set and never deletes it; it sets PTB's documented `PTB_TIMEDELTA=1` opt-in. | Removing a webhook is the owner's decision. |
| I-070 | Messaging retention: receipts and sent or failed outbox rows after 7 days, pruned by `talos serve` once a day and by `talos state purge`; unsent outbox rows and the polling offset are never pruned. | Telegram keeps unconfirmed updates 24 hours, so older receipts cannot meet a redelivery. |
| I-071 | The test network guard allows local Unix sockets and refuses every other family; a test pins that. | The control socket must be testable without opening the network. |
| I-072 | Review fix: after 6 days without a received update, the poller asks Telegram without an offset and re-anchors the stored offset to the first update returned. The Bot API numbers the next update at random after at least a week without updates. | A stale offset would otherwise confirm and drop every new owner message. |
| I-073 | Review fix: only routine events (started, revising, completed) count against the hourly notification cap; approvals, failures and blocks are always sent. A held-back summary takes a freed slot first. Progress notices default to once a minute per goal. | A busy hour must never bury a decision the owner has to make. |
| I-074 | Review fix: every `allowed_chat_ids` entry must be positive and equal to an allowed user id (that user's private chat). Notifications go to the first. | Fail closed: approval codes never reach a group. |
| I-075 | Review fix: on stop, the poller, outbox sender and notifier stop at once; queued replies get only the 5-second flush. | A Telegram rate limit or outage must not hold a stop past 35 seconds or past a second signal. |

## Phase 8 independent implementation choices (awaiting milestone sign-off)

The owner approved independent offline work and the quarantine-first refinement in
this session. These implementation choices do not authorize integration or deployment.
Phase-prefixed ids avoid colliding with decisions being added independently in Phase 6/7.

| ID | Choice | Rationale |
|---|---|---|
| P8-01 | Restore publishes only authenticated ciphertext in sealed quarantine. There is no extraction or activation API. Both durable state openers reject inhibition/quarantine before and after acquiring their locks. | Selectively revoking known grants cannot account for later deletions, decisions or future interface state. Even without the marker, there is no restored runnable database. |
| P8-02 | AES-256-GCM-SIV through the locked `cryptography` dependency, a random 32-byte symmetric recovery key, random 12-byte nonce and the full authentication tag over all manifest/payload bytes; format magic is associated data. | Use a maintained authenticated cipher. The key authenticates a key holder, not distinct signer identity; checksums only establish internal consistency. |
| P8-03 | Reuse database then run-ledger locks; hold both through durable inhibition, capture, publication and source revalidation. Failures after inhibition keep a marker across reboot. Host mask/stop/cgroup verification remains an administrator prerequisite. | Close normal startup races without introducing a competing lock. Application checks are not a substitute for quiescing editors or uncontained workers. |
| P8-04 | Include all private files under current memory/runs/work roots except active lock files; reject unknown roots. Preserve raw SQLite sidecars and a separate logical image checked in memory. No restored files are opened writable. | Avoid guessing which scratch, hold or owner-edit evidence is disposable; force a new inventory when Phase 6 arrives. |
| P8-05 | Cap offline format at 10,000 entries, 32 MiB decoded data including the logical database image, and 64 MiB JSON. Publish verified ciphertext without overwrite. | Bound parsing and memory use; larger production states need a reviewed streaming solution. |
| P8-06 | State validity and a synthetic foreground lock/signal harness only. Production readiness/heartbeat/interface health and actual systemd behavior remain contracts and target tests. | Avoid pretending missing Phase 7 interfaces exist. No provider, scheduler, timer, purge, network or activation is enabled. |
| P8-07 | Integration with Phases 6 and 7 (owner-approved 2026-12-14): backups add `workspace/` (drafts, unimported edits, authorized Git history) and leave out the whole `runtime/` tree. The permission, link, owner and mount checks are unchanged. | P8-04 asked for a new inventory once Phase 6 arrived. The socket and health file are regenerated and must never come back from an archive. |
| P8-08 | Git runs with umask 077 for its own subprocess only (never process-wide). `talos workspace repair <goal>` makes an older goal workspace owner-only by changing permissions alone; it scans first and refuses links, other owners and special files without changing anything. | Owner-approved: enforce owner-only files and keep the backup's privacy check instead of relaxing it. The repair preserves history and contents. |
| P8-09 | A backup checks goal workspaces for group/other access before it takes its maintenance hold and refuses with the repair command. The same condition found under the hold (a race) still inhibits startup, as P8-03 requires. | A known, repairable condition must not leave the owner with a held state they can only clear by hand. |
| P8-10 | `talos serve` creates `runtime/` only after the database and run ledger opened, so held or quarantined state gets no runtime files. Restore stays sealed (no activation); the future activation procedure, including the fresh Telegram boundary (discard and confirm waiting updates without executing them, drop the restored outbox, then the restored notice), is design text in the Phase 7 deployment contract. | Owner-approved: no live activation. The earlier contract text told Phase 8 to set the restored notice and to send the restored outbox, which would contradict the sealed quarantine. |
| P8-11 | Check state markers before connecting to the control socket, starting it or handling a request. Reject Git shared repositories. Inspect the entire goal before repairing permissions and recheck each opened entry before changing it. | Existing connections can outlive changes to state markers. Shared Git settings can override the private umask. Mounted subtrees and hard links could expose unrelated files to permission changes. |
