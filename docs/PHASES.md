# Build phases and milestones

## Phase 0 — Foundation
Create uv project, typed configuration, module skeleton, pytest suite, lint/type checks, README setup instructions and fake provider fixtures. Define threat model, privacy classifications, four separate storage roots, deny-by-default policy and synthetic privacy tests. Use no live credentials or personal data.
Acceptance: fresh checkout can run tests; invalid config produces understandable errors; no secrets tracked; restricted and unknown classifications denied for cloud; separate roots validated.

## Phase 1 — Provider interface
Define provider contract for bounded, permitted prompts and standardized result/events. Fake providers simulate success, timeout, malformed response, rate limiting and auth error. Investigate official installed CLI capabilities (documentation and help output, without sending model requests) before designing each real adapter. Start with read/draft-only operations. Implement destination policy checks with fakes; real adapters remain disabled and no live provider calls are made until isolation (Phase 2) and privacy gates pass and the owner approves.
Acceptance: same contract suite passes for fakes; no live provider calls; unavailable provider does not crash service.

## Phase 2 — Execution engine
Implement async lifecycle management of approved CLI subprocesses, output limits, cancellation, timeouts, concurrent stderr/stdout handling and terminal cleanup. Apply resource limits and isolation before live use; any real adapter smoke test comes after these are tested, is opt-in and is clearly reported. No shell interpolation or arbitrary subprocess commands.
Acceptance: fake subprocess fixtures test parallel execution, bounded concurrency, failure, cancellation, timeout and cleanup. No leaked capacity or orphaned processes in tests.

## Phase 3 — Durable persistence
Implement schema and migrations from ARCHITECTURE.md, transaction-safe state changes, immutable artifact metadata and redacted history. Reconcile unfinished work after restart. Store observed provider usage and cooldowns separately from estimates. Minimize stored text and test redaction and retention.
Acceptance: migration, restart, integrity and interrupted-task tests; no duplicate execution records from repeated events; unknown usage remains unknown.

## Phase 4 — Planning, scheduler and router
Begin with synthetic DAGs; then optionally enable bounded goal decomposition for supported productivity tasks. Validate plans before dispatch. Schedule dependency-ready work, reserve capacity, route by eligibility and capability, and record decisions. No autonomous external actions or unrestricted agent tools. Enforce classification and approved destination before planning and dispatch; no local-only cloud fallback.
Acceptance: parallel independent branches, dependency ordering, cycle rejection, cancellation propagation, unavailable-provider pause and fair scheduling tested with fakes.

## Phase 5 — Independent review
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
