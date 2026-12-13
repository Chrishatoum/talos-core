# Phase 7 implementation plan

Status: **awaiting owner approval**. No implementation until the design and dependency choice
are approved.

## Task sequence

1. Add durable Telegram update records and allowlist models.
2. Add a pure command/callback parser with fixed formats.
3. Add a transport-neutral `TelegramInterface` and fake transport.
4. Add the application service facade reused by local CLI and Telegram.
5. Implement synthetic `/task`, `/status`, `/tasks`, `/limits`, `/cancel`,
   `/approvals` and `/help`.
6. Bind callbacks to review/disclosure requests, owner, task, version digest and expiry.
7. Add status-only notification throttling and restart replay behavior.
8. Add privacy, replay, allowlist, callback and restart tests.
9. Update progress and commands; leave live credentials and providers disabled.

## Dependency choice

Default proposal: add `python-telegram-bot` only after owner approval. It may be added behind
the transport interface and only used in a synthetic/fake test configuration until a later
deployment milestone.

Alternative: implement the Telegram HTTP Bot API transport directly with the standard library.
This avoids a dependency but requires a larger protocol and test surface.

## Constraints

- No live provider calls.
- No personal or confidential Telegram content.
- No external mutations.
- One process; no scheduler command in Telegram.
- Strict allowlist from owner configuration.
- No free-form callback or model text interpreted as authorization.
- Fixed, bounded, sanitized messages.
- Durable deduplication and callback binding.
- All state changes use existing store transactions.
