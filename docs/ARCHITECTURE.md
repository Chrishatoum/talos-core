# Architecture

## Control plane

The orchestrator owns state and decisions. Providers are interchangeable, short-lived CLI workers, not persistent agents. Telegram is the first interface; interfaces must not contain scheduling or policy logic.

```mermaid
flowchart TD
  T["Telegram"] --> A["Application service"]
  A --> P["Planner"]
  P --> S["Scheduler"]
  S --> R["Router"]
  R --> E["Executor"]
  E --> V["Independent verification"]
  V --> S
  V --> H["Approval manager"]
  A --> D[("SQLite")]
  S --> D
  H --> D
```

## Module layout

```
talos-core/
  src/talos/
    config.py
    models.py
    errors.py
    __main__.py  # check-config, runs, state, grants, task, goal, destination
    service.py   # Later: application service
    state_guard.py # Shared inhibition checks at durable state openers
    operations/  # Offline maintenance, authenticated snapshots, sealed quarantine, rehearsal
    atlas/       # Planning: trusted plans and their validation
    nexus/       # Scheduling and routing: readiness, router, requests, scheduler, status
    forge/       # Provider adapters and execution
    council/     # Validation and independent review
    sentinel/    # Policy and privacy gateway
    memory/      # Persistence: database, content files, records, grants, journal, recovery, retention
    gate/        # Human approval
    command/     # Telegram and future web interface
    pulse/       # Telemetry
    bridge/      # Future scoped connectors
    vault/       # Scoped context reads and delivery, not personal data
  frontend/     # Later
  tests/
  docs/
  pyproject.toml
  .env.example
```

### Data and contracts
- Content label: classification, domains, categories. Required on every content item, including goal text, context, artifacts and review input. Derived content takes the highest input classification and all input domains and categories.
- Goal: ID, owner, text, domain, creation time, priority, content label.
- Task: goal ID, role, requirements, acceptance criteria, dependencies, input artifact IDs, status, attempt budget.
- Execution: task ID, provider, model if known, timestamps, exit status, redacted events, output artifact ID, usage observations.
- Artifact: immutable version ID, content digest, local path, producer, provenance.
- Verification: artifact version, independent provider, criteria-level verdicts, evidence, required fixes, deterministic check results.
- Authorizations are three separate types that never substitute for one another:
  - Disclosure grant: domain, category, purpose, destination, expiration, revocation state; single-use grants add the exact content digest.
  - Artifact review approval: exact artifact version digest, owner, state, expiration, decision time.
  - External action authorization: exact action digest and scope, owner, state, expiration, decision time. Not implemented in the PoC.
- Provider state: configured capabilities, supported output formats, authentication state, concurrency, cooldown, last observed availability, estimated usage and confidence.

### Persistence
SQLite with migrations, foreign keys, WAL and bounded transactions. Built in Phase 3 (standard library `sqlite3`, hand-written SQL migrations): content, goals, tasks, dependencies, grants, decisions (with their digests and grants), executions, execution_events, artifacts (with their inputs) and observations. `verifications`, review replies, attempt sources and revisions arrived in Phase 5 (migration 0004, D-045 to D-050); `review_approvals` arrives with Phase 6 (D-027). Every column is typed with checks on closed values and there is no free-text column; task text and drafts are private files named by digest beside the database (D-025). Only `memory/database.py` imports `sqlite3`, and `sentinel` and `forge` depend on interfaces (`Grants`, `DispatchJournal`), not on `memory`. The dispatcher records every attempt: the disclosure decision, the spending of grants and the new attempt commit in one transaction before the provider is called (D-024, D-028). A restart marks every unfinished attempt interrupted and never runs anything again. Retention is 30 days for content and 180 days for history after a goal ends, by owner command only (D-026). An external action table is added only if such actions are ever designed. Keep API keys and private raw logs out of the DB. Use UTC timestamps; display local timezone (Europe/Zurich). Distinguish process lifecycle from task correctness. Reconcile interrupted runs on restart, never silently repeat consequential actions.

### Routing
Use deterministic policy and capability matching, not an extra LLM call for every route. Exclude unavailable, unauthorized, unqualified, rate-limited or saturated providers and any provider that produced the artifact being independently reviewed. Prefer suitable capacity and reliability; unknown quota is unknown, not zero or full. Quota observations are advisory unless officially authoritative. Stable tie-breaking, clear reasons and bounded retries. Pause when no eligible provider is available. Do not treat rate limits as an invitation to circumvent provider policy.

### Scheduling
Event-driven readiness: dependencies must be satisfied and resources available. Maintain global and per-provider limits; reserve both atomically before dispatch; release on every exit path. Prioritize ready tasks without starving older work. A pending human decision consumes no worker slot. In-memory process handles are transient; SQLite is durable. Use bounded timeouts, cancellation and supervised cleanup.

### Workspace
Separate public application code from private talos-vault. Organize permanent domains as directories, isolated temporary task branches/workspaces for draft changes where appropriate. Git checkpoints and diffs are useful recovery tools, not security boundaries. Keep personal data out of remote repos unless explicitly approved.

## Mandatory privacy gateway
The storage contract and classifications in SAFETY.md are normative. A trusted privacy gateway precedes every provider invocation (including planning and review). It checks purpose, task domain scope, content labels, destination and disclosure authorization, then supplies minimal immutable context. Sentinel decides (`sentinel/`); the vault gateway (`vault/`) is the only reader of vault content and authorizes nothing; the dispatcher (`forge/`) is the one route to a provider and has Sentinel judge the exact bytes of every item immediately before the call. Provider replies and events are untrusted data. Destinations and their locality are declared by trusted application code, never by configuration or by a provider. A local program that forwards data to a remote service is a cloud destination. Workers have no direct vault access. Keep application code, vault, runtime state and credentials in four separate locations. A local-only task with no available local processor must remain pending. Persist metadata rather than sensitive message bodies by default; restrict artifact access and retention.


### Implementation status
Phase 0 implements the labels, policy, disclosure grants (in memory; durable since Phase 3), storage root checks, configuration and vault reading. Phase 1 adds the provider contract and dispatcher. Phase 3 adds durable memory in `memory/` (see Persistence). Phase 4 adds trusted plans (`atlas/`) and the scheduler (`nexus/`): a plan is validated and stored in one transaction; readiness, waiting reasons and routing decisions are recorded in SQLite and recomputed after a restart; the router is a pure function of the task's effective label (derived from every item it would send), capabilities and destination pauses; each dispatch is built from stored text and the exact dependency drafts the plan declares; cancellation and destination holds are shown separately; nothing is retried without the owner. The scheduler is a library only (D-033). Phase 2 adds the execution engine in `forge/`: the dispatcher reserves capacity, an executor records each run and starts a supervisor, and the supervisor owns one process group; capacity returns only on evidence of cleanup. Only fake providers and a fake program exercise it; no real adapter exists. All of this runs inside one process and are not operating-system isolation. See THREAT_MODEL.md and PROGRESS.md.

Phase 7 adds `talos serve` (`serve.py`): one process runs the scheduler, the Telegram poller, the outbox sender and the notifier, with simulated workers only. `talos/service.py` is the Telegram-independent application service (submit, status, tasks, history, workers, limits, approvals, cancel, pause) that a later web dashboard can reuse. `command/telegram.py` commits each update, its effect, its structured reply and the polling offset in one transaction; `command/outbox.py` renders replies at delivery and sends them rate-limited; `command/notify.py` groups and throttles notifications; `command/botapi.py` is the only module importing `python-telegram-bot` and is used only with `transport = "bot-api"` and `serve --live-telegram`. `command/control.py` serves owner commands on a private Unix socket in `<state>/runtime/` (peer uid checked, fixed request types). Telegram never approves a disclosure or an override, and approves a draft only after its full local presentation (D-065). The Phase 8 contract is in `docs/design/phase-7-deployment-contract.md`.

Phase 6 adds owner review and the local draft workspace. Review and disclosure requests are
durable and bind the exact presented version or grant set. Owner imports create owner-authored
attempts; draft approval, disclosure approval and external authorization remain separate.
Authorized goals may use private Git checkpoint repositories, but TALOS checkpoints stored
bytes through Git plumbing and never stages or commits the owner's working files. Purged goals
record workspace cleanup in the database and retry it on open. These paths are local CLI only;
fake workers and synthetic content only.

## Branding and deployment model

**TALOS — Many minds. One guardian.**

| Subsystem | Responsibility |
|---|---|
| Talos Core | Generic orchestration harness and application control plane |
| Talos Atlas | Goal decomposition and bounded task planning |
| Talos Nexus | Dependency scheduling and provider selection |
| Talos Forge | Isolated subprocess execution and provider adapters |
| Talos Council | Independent validation, review and testing |
| Talos Sentinel | Privacy, security and access policy |
| Talos Vault | Private local knowledge store; only scoped context via Sentinel |
| Talos Memory | Durable runtime state and future relationship index |
| Talos Gate | Human review and authorization |
| Talos Command | Telegram first; private dashboard later |
| Talos Pulse | Provider health, quota observations and performance |
| Talos Bridge | Future scoped integrations |

A modular Python monolith: one code repository, one application, logical modules rather than separate microservices. Keep the future frontend inside talos-core. The talos-vault directory is not a GitHub repository; optional local Git history only. Runtime state and credentials remain outside the checkout. Subsystem names are branding, not independent deployment or repository requirements.

## Optional session and weekly routing

Nexus accepts synthetic quota reports through trusted Python wiring. The ordinary
routing table keeps its existing behavior when `quotas` is empty. To model a
subscription, assign its destination a `QuotaPolicy` in `RoutingTable.quotas`.
For example, the following policy keeps 10 session points and 5 weekly points
in reserve. It estimates a writer dispatch at 4 session points and 2 weekly points.

```python
from talos.nexus.quota import Allowance, QuotaPolicy, QuotaReport

policy = QuotaPolicy(Allowance(10, 5), {"writer": Allowance(4, 2)})
# After wiring the table with quotas={"fake-cloud": policy}
scheduler.report_quota(
    "fake-cloud", QuotaReport(Allowance(80, 45), now, session_reset, weekly_reset)
)
```

Use timezone-aware times and supply reports on the scheduler loop. A new report
wakes the scheduler. A metered destination needs both windows, a role estimate
and a report younger than five minutes by default. Either reset invalidates the
report. Only a fresh observation restores allowance. After restart metered
destinations wait for new observations. No eligible destination yields
`no_destination`. Existing disclosure and review rules still apply.

With quota routing enabled, available slots take priority. If the first eligible
destination is unmetered it keeps precedence. Otherwise compare metered options
by the smaller of the two remaining percentages after reserve and estimated cost.
More room wins, then earlier reset, then configured preference and destination ID.
Estimates are deducted before launch, refunded for denied or busy dispatches,
and reconciled by newer observations. An in-flight estimate survives refresh.

This is an in-memory scheduling heuristic. It cannot guarantee actual usage.
Model one destination per independent allowance. Shared subscription pools,
live usage collection and provider-specific cost calibration remain future work.
