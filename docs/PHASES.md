# Build phases and milestones

## Phase 0 — Foundation
Create uv project, typed configuration, module skeleton, pytest suite, lint/type checks, README setup instructions and fake provider fixtures. Define threat model, privacy classifications, four separate storage roots, deny-by-default policy and synthetic privacy tests. Use no live credentials or personal data.
Acceptance: fresh checkout can run tests; invalid config produces understandable errors; no secrets tracked; restricted and unknown classifications denied for cloud; separate roots validated.

## Phase 1 — Provider interface
Define provider contract for bounded, permitted prompts and standardized result/events. Fake providers simulate success, timeout, malformed response, rate limiting and auth error. Investigate official installed CLI capabilities (documentation and help output, without sending model requests) before designing each real adapter. Start with read/draft-only operations. Implement destination policy checks with fakes; real adapters remain disabled and no live provider calls are made until the isolation gate below is passed.
Acceptance: same contract suite passes for fakes; no live provider calls; unavailable provider does not crash service.

## Phase 2 — Execution engine
Implement async lifecycle management of approved CLI subprocesses, output limits, cancellation, timeouts, concurrent stderr/stdout handling and terminal cleanup. Apply basic resource limits. This milestone runs fake programs only and provides no operating-system isolation; real providers stay disabled. No shell interpolation or arbitrary subprocess commands.
Acceptance: fake subprocess fixtures test parallel execution, bounded concurrency, failure, cancellation, timeout and cleanup. No leaked capacity or orphaned processes in tests, for fake workers that stay in their process group.

## Isolation gate — required before any live use
A named milestone with its own design and approval. It may be scheduled after any later phase, but nothing live precedes it. Until it is passed, real provider calls, including smoke tests, and personal data stay disabled. It covers OS isolation (separate users and containment of every worker process), filesystem restrictions, network egress restrictions, credential handling (including ambient CLI configuration and connectors) and the privacy gates in SAFETY.md, including binding configuration containment to the opened file and enforcing or verifying vault mount boundaries. A real adapter smoke test comes only after the gate, is opt-in and is clearly reported.
Acceptance: each control demonstrated on the target host, and the owner's approval recorded. A demonstration on a development machine does not count for the target host.

## Phase 3 — Durable persistence
Verification and review approval tables arrive with Phases 5 and 6 (D-027).
Implement schema and migrations from ARCHITECTURE.md, transaction-safe state changes, immutable artifact metadata and redacted history. Reconcile unfinished work after restart. Store observed provider usage and cooldowns separately from estimates. Minimize stored text and test redaction and retention.
Acceptance: migration, restart, integrity and interrupted-task tests; no duplicate execution records from repeated events; unknown usage remains unknown.

## Phase 4 — Planning, scheduler and router
No automatic retry until the ambiguous slow start is resolved: a run reported `unavailable`
may have executed and read its input (PROGRESS.md, Phase 2).
Begin with synthetic DAGs; then optionally enable bounded goal decomposition for supported productivity tasks. Validate plans before dispatch. Schedule dependency-ready work, reserve capacity, route by eligibility and capability, and record decisions. No autonomous external actions or unrestricted agent tools. Enforce classification and approved destination before planning and dispatch; no local-only cloud fallback.
Acceptance: parallel independent branches, dependency ordering, cycle rejection, cancellation propagation, unavailable-provider pause and fair scheduling tested with fakes.

## Planned routing upgrade (with the first real adapters, after the isolation gate)
Owner-written capability profiles and effort levels (Quick, Standard, Deep) choose the best eligible model deterministically, after the privacy floors; reported usage and cooldowns steer away from saturated providers; later, TALOS's own review outcomes adjust preferences (D-044). No pre-routing AI classification of task text.

## Phase 5 — Independent review
The review level is the owner's choice per goal or task (D-039): none (default), checks only, independent review, or independent review then owner approval.
Implement criteria-based verification, deterministic checks, provenance and distinct-provider constraints. For ordinary code tasks, use independently designed tests in a controlled environment; limit review to two revision rounds. Escalate inconclusive outcomes. Reviewers require independent destination authorization and receive only minimum needed context.
Acceptance: same-provider review rejected; failing tests block completion; changed artifact invalidates verdict; no reviewer available results in waiting state.

## Phase 6 — Human review and draft workspace
Implement durable review requests, artifact digests, approve/reject/edit decisions, expiration and owner checks. Save local drafts with Git checkpoints where authorized. Add separate approvals for data disclosure, binding destination, exact content, purpose and expiry. PoC never performs external mutations.
Acceptance: approval survives restart, replay and stale approvals fail, pending approval uses no execution slot, user can see exact draft.

## Phase 7 — Telegram PoC
Use long polling and strict allowlists. Implement commands described in WORKFLOW.md, notification throttling, safe formatting, callbacks and update deduplication. Use synthetic content and status-only notifications for private work; sensitive review takes place locally. Use the same service API as local CLI.
Acceptance: authorized test user submits supported goal, receives independently verified draft and reviews it; unauthorized message rejected; bot restart preserves history; no external mutation capability.

## Phase 8 — Hardening and deployment
Ubuntu host, dedicated unprivileged account, systemd supervision, private configuration, Tailscale for administration, backup/restore test, retention settings, manual OAuth login where officially supported. Verify current CLI behavior and subscription policies. Document lid/power settings according to host hardware. Verify encrypted storage/backups, restore procedures, private directory ownership and provider privacy settings before requesting permission to onboard real data.
Acceptance: restart recovery and backup restore demonstrated; failures visible; no public dashboard or credentials in repository.

## Phase 9 — Beyond PoC
FastAPI with SSE, React/TypeScript/Vite dashboard, dependency graph and diffs; private vault with Markdown/YAML and optional SQLite FTS5 entity index; approved read-only connectors; optional local model; WhatsApp only after official eligibility verification. Treat external write workflows as separately designed, explicitly authorized integrations, not default agent capabilities. Adaptive routing only after sufficient reliable evidence.
