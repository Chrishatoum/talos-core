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
    __main__.py  # check-config, runs
    service.py   # Later: application service
    atlas/       # Planning
    nexus/       # Scheduling and routing
    forge/       # Provider adapters and execution
    council/     # Validation and independent review
    sentinel/    # Policy and privacy gateway
    memory/      # Persistence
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
SQLite with migrations, foreign keys, WAL and bounded transactions. Tables: goals, tasks, dependencies, executions, execution_events, artifacts, verifications, disclosure_grants, policy_decisions, review_approvals, provider_observations. An external action table is added only if such actions are ever designed. Keep API keys and private raw logs out of the DB. Use UTC timestamps; display local timezone (Europe/Zurich). Distinguish process lifecycle from task correctness. Reconcile interrupted runs on restart, never silently repeat consequential actions.

### Routing
Use deterministic policy and capability matching, not an extra LLM call for every route. Exclude unavailable, unauthorized, unqualified, rate-limited or saturated providers and any provider that produced the artifact being independently reviewed. Prefer suitable capacity and reliability; unknown quota is unknown, not zero or full. Quota observations are advisory unless officially authoritative. Stable tie-breaking, clear reasons and bounded retries. Pause when no eligible provider is available. Do not treat rate limits as an invitation to circumvent provider policy.

### Scheduling
Event-driven readiness: dependencies must be satisfied and resources available. Maintain global and per-provider limits; reserve both atomically before dispatch; release on every exit path. Prioritize ready tasks without starving older work. A pending human decision consumes no worker slot. In-memory process handles are transient; SQLite is durable. Use bounded timeouts, cancellation and supervised cleanup.

### Workspace
Separate public application code from private talos-vault. Organize permanent domains as directories, isolated temporary task branches/workspaces for draft changes where appropriate. Git checkpoints and diffs are useful recovery tools, not security boundaries. Keep personal data out of remote repos unless explicitly approved.

## Mandatory privacy gateway
The storage contract and classifications in SAFETY.md are normative. A trusted privacy gateway precedes every provider invocation (including planning and review). It checks purpose, task domain scope, content labels, destination and disclosure authorization, then supplies minimal immutable context. Sentinel decides (`sentinel/`); the vault gateway (`vault/`) is the only reader of vault content and authorizes nothing; the dispatcher (`forge/`) is the one route to a provider and has Sentinel judge the exact bytes of every item immediately before the call. Provider replies and events are untrusted data. Destinations and their locality are declared by trusted application code, never by configuration or by a provider. A local program that forwards data to a remote service is a cloud destination. Workers have no direct vault access. Keep application code, vault, runtime state and credentials in four separate locations. A local-only task with no available local processor must remain pending. Persist metadata rather than sensitive message bodies by default; restrict artifact access and retention.


### Implementation status
Phase 0 implements the labels, policy, in-memory disclosure grants, storage root checks, configuration and vault reading. Phase 1 adds the provider contract and dispatcher. Phase 2 adds the execution engine in `forge/`: the dispatcher reserves capacity, an executor records each run and starts a supervisor, and the supervisor owns one process group; capacity returns only on evidence of cleanup. Only fake providers and a fake program exercise it; no real adapter exists. All of this runs inside one process and are not operating-system isolation. See THREAT_MODEL.md and PROGRESS.md.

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
