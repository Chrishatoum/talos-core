# Phase 7 design: Telegram PoC

Status: **draft for owner review**. Synthetic content only. This phase adds no live provider,
personal data, external mutation or Telegram bot credentials.

## Intent

Phase 7 exposes the existing application service through Telegram using long polling:

- one owner numeric user/chat allowlist;
- synthetic `/task`, `/status`, `/tasks`, `/limits`, `/cancel`, `/approvals` and `/help`
  commands;
- status-only notifications for private work;
- immutable, expiring inline approval callbacks;
- update deduplication across Telegram restarts;
- no external writes or model-driven commands.

The Telegram adapter is an interface only. Scheduling, policy, state and approval decisions
remain in `talos/service.py` and existing Phase 3–6 modules.

## Scope

In scope:

- strict numeric owner allowlists;
- command parsing and fixed response templates;
- synthetic goal submission and status queries;
- callback binding to request id, task id, artifact digest and expiration;
- durable update deduplication;
- restart recovery;
- status-only notifications;
- retry and rate-limit-safe polling;
- privacy tests for payload omission;
- fake Telegram transport tests.

Out of scope:

- real Telegram credentials or bot polling against Telegram;
- real providers or personal data;
- sensitive draft previews or confidential Telegram notifications;
- external mutations;
- free-form text interpreted as approval;
- public inbound access;
- arbitrary shell or model-generated commands;
- a public web dashboard.

## Safety rules

- Telegram never performs policy, scheduling or approval logic.
- Every goal text carries the existing closed content label. Synthetic Phase 7 goals default
  to PUBLIC for Telegram tests unless the test injects a more restrictive label.
- Telegram rejects missing, unknown or mismatched numeric user/chat ids.
- Callback approval requires the exact owner, request id, task id, artifact digest and a
  presentation that is not expired or already decided.
- A callback never grants disclosure. Draft approval and disclosure approval remain separate.
- Notifications contain ids and status categories only. Draft bytes, corrections and reviewer
  text never enter Telegram.
- Bot tokens remain outside the repository and outside synthetic fixtures.
- Restart deduplication is durable. Replayed updates and callbacks have no additional effect.

## Service API

Phase 7 adds a shared application service that both the local CLI and Telegram call:

- `submit_goal(...)`;
- `goal_status(goal_id)`;
- `task_status(task_id)`;
- `cancel_task(task_id)`;
- `cancel_goal(goal_id)`;
- `inbox(owner_id)`;
- `approve_draft(request_id, code)`;
- `reject_draft(request_id, code)`.

Telegram must not duplicate any state or policy logic already implemented in Gate, Nexus,
Sentinel or Memory.

## Transport

The transport is behind a small interface:

- `TelegramTransport.receive()` yields typed updates;
- `TelegramTransport.send(message)`;
- `TelegramTransport.answer_callback(callback_id)`.

The production adapter will use the official `python-telegram-bot` package if dependency
approval is granted. Tests use an in-process fake transport and synthetic updates. No real
Telegram polling or credentials are used in the milestone.

## Acceptance

The phase passes only if:

- fake transport tests prove allowlist enforcement;
- synthetic goals reach durable state;
- status and task commands use the shared service;
- callback replay and stale callbacks fail closed;
- bot restart preserves update and approval state;
- notifications contain no private payload;
- no external mutation command exists;
- no live provider or personal data is enabled.
