# Phase 7 design: Telegram as the primary messaging interface

Status: **approved by the owner on 2026-12-13 with refinements R1 to R5 (below).** Replaces
the first Phase 7 draft.
Synthetic content and simulated workers only. Nothing here contacts Telegram, uses a bot
token, enables a real provider or performs an external action.

## Intent
Telegram is TALOS's primary messaging interface (WhatsApp is on hold indefinitely). From a
phone, the owner submits work, follows its progress, sees what waits for a decision, pauses
dispatch, and approves a draft they have already examined locally. Telegram never carries
draft text, never approves a disclosure and never overrides a review.

The Telegram adapter is an interface only. Every decision is made by the existing modules
through one application service, which the CLI and the future web dashboard reuse.

## What changes from the first draft
| # | Finding (7515a2b) | Resolution |
|---|---|---|
| 1 | The update was committed before its command ran; a crash in between lost the command. | One transaction records the update, applies its effect, queues the reply and advances the stored offset. Telegram is told only afterwards (next `getUpdates` offset). |
| 2 | A callback could approve a disclosure. | Disclosure approval is local only; a disclosure button does not exist and crafted callback data is refused. |
| 3 | `/task` started nothing and labelled text PUBLIC in an unregistered domain. | Owner-configured label (INTERNAL or stricter), a trusted plan template, and the scheduler running in the same process. |
| 4 | A callback could approve a draft the owner never saw. | Telegram approves only a review request that `draft show` opened locally, still open and unexpired, for the current version. |
| 5 | Messages from strangers raised errors. | Silently ignored, confirmed to Telegram, nothing about the sender stored. |
| 6 | `/tasks` had no length bound. | Every message is at most 4,096 characters; lists are capped with "and N more". |
| 7 | `telegram_updates` grew forever. | Messaging records have retention (below). |
| 8 | The plan still said "no implementation until approved". | Plan rewritten. |

## Approaches
- **Chosen: one long-running process, `talos serve`,** holding the state lock and running the
  scheduler, the Telegram poller, the outbox sender and the notifier as asyncio tasks.
  Commands and the scheduler share one database connection and one transaction discipline.
- Rejected: a separate bot process talking to TALOS. The state database has one opener by
  design (Phase 3); a second process would need its own protocol and locking.
- Rejected: webhooks. They need public inbound access (SAFETY.md).

## Process and lifecycle (`talos serve`)
- `talos serve [--config PATH]` starts in the foreground: open memory (recovery and pending
  workspace cleanups run as today), build the scheduler, start the transport, poller,
  sender and notifier, write health, and run until SIGINT or SIGTERM.
- **Workers and destinations:** Phase 7 runs only `runtime.mode = "simulated"`. The
  configuration cannot define destinations (config.py), so simulated mode uses a built-in
  registry of three simulated destinations, `sim-local` (local processor, vendor `sim-a`),
  `sim-cloud-1` (cloud, vendor `sim-b`) and `sim-cloud-2` (cloud, vendor `sim-c`), with
  deterministic in-process simulated workers (`forge/simulated.py`). Three vendors let
  independent review run. Any other mode refuses to start.
- **Shutdown:** stop polling, stop dispatching new attempts, wait up to 30 seconds for
  in-flight attempts, then cancel the rest (they end `interrupted` and wait for the owner, as
  in Phase 4), flush the outbox for up to 5 seconds, write final health, close the database.
  A second signal skips the waits.
- **Exit codes:** 0 after a clean shutdown; 1 for a configuration or state refusal before
  start; 2 for a fault after start (state stays consistent; restart recovers).
- **Runtime directory (R1):** `<state>/runtime/` (0700) holds `serve-health.json` and
  `control.sock`. Never `<state>/runs/`: the run ledger treats any unexpected entry there as an
  unreadable record and holds every destination.
- **Health:** `<state>/runtime/serve-health.json`, 0600, rewritten atomically every 15 seconds:
  pid, started at, last scheduler cycle, last successful poll, transport mode, paused flag,
  outbox backlog, in-flight count, version. Ids and counts only. `talos health` prints it and
  exits 1 if it is older than 60 seconds or absent.

## Owner commands while TALOS runs (owner decision 1: control socket approved)
The CLI's owner commands (`draft show`, `draft approve`, `disclosure show`, `task retry`,
...) open the database and so need TALOS stopped. Telegram can approve only a draft presented
locally, so with the service running the owner would have to stop it to run `draft show`.
- **Approved: a private local control socket.** `talos serve` listens on
  `<state>/runtime/control.sock` (Unix domain socket only, directory 0700, socket 0600; the peer's uid must equal the
  service's uid, checked with `getpeereid`/`SO_PEERCRED`). Owner CLI commands use it when the
  service is running and open the database directly when it is not. The socket accepts only
  the existing owner commands as fixed request types, runs them through the same
  application service, and never accepts arbitrary code or paths outside the existing rules.
  No network listener of any kind. Under Phase 8's dedicated service account the owner
  administers as that account (for example `sudo -u talos`), so the uid check holds.

## Application service (`talos/service.py`)
Telegram-independent; returns typed results, never Telegram text.
- `submit(text, raise_to) -> Submitted` (goal id, task ids, label, level)
- `overview() -> Overview` (counts by status, paused, in flight, waiting for the owner)
- `tasks(limit) -> TaskList` (active and waiting tasks, newest first, with status text)
- `workers() -> Workers` (destinations: kind, vendor, state, slots in use, current task ids)
- `limits() -> Limits` (per destination: trusted quota report if any, else unknown)
- `approvals() -> Approvals` (inbox entries: draft decisions and disclosure waits)
- `cancel(task_ref) -> CancelOutcome`
- `pause() / resume() -> PauseState`
- `history(limit) -> TaskList` (recently ended tasks)
- `approve_presented(request_id, code) / reject_presented(request_id, code)`
It composes GateService, SchedulingStore, the scheduler and the template planner. The CLI's
existing commands keep calling GateService and the stores; the control socket calls the
service.

## Task submission
- **Label (owner decision, 2026-12-13):** `[telegram.submission]` requires `classification`
  (INTERNAL or stricter), `domain` and `category`, all registered. Without it `/task`
  refuses. A message may raise the classification for one task with a leading
  `confidential:`; it can never lower it. **`restricted:` and `secret:` are refused**, and
  the reply says to submit locally: SAFETY.md says the PoC never processes RESTRICTED content
  through Telegram, and the text has already passed through Telegram by then. Refused text is
  not stored.
- **Plan:** model planning waits for the isolation gate (D-031). `/task` uses a trusted
  template in `atlas/intake.py`: one goal, one writer task whose requirements are the
  message, the configured criteria (`[telegram.submission] criteria`, 1 to 8 lines) and the
  configured review level (default `independent_and_owner`). The template is validated by
  `validate_plan` like any plan. Multi-task plans such as "4 tasks planned" need model
  planning and come later.
- **Limits:** 1 byte to 4 KiB of UTF-8 text, one message; no attachments, voice or media
  (ignored with a fixed reply).
- **Exactly once:** the goal and task are created in the same transaction as the update
  receipt, so a crash either loses both (Telegram redelivers) or keeps both (the redelivery
  is a duplicate and repeats the stored reply).
- The goal text is labelled INTERNAL or stricter, so it is never echoed to Telegram. Replies
  name ids, label and level only.

## Commands
Private chat only; one line; `/cmd@botname` accepted. Ids may be given as a unique prefix of
at least 8 hex characters; an ambiguous or unknown prefix is refused.

| Command | Reply |
|---|---|
| `/start` | What TALOS can and cannot do from Telegram, then `/help` |
| `/help` | Command reference |
| `/task <text>` | Goal created: ids, label, review level, "dispatch paused" if paused |
| `/status` | Counts by status, paused or running, waiting for you, last cycle |
| `/tasks` | Active and waiting tasks, at most 15, with status text and revision round |
| `/workers` | Each destination: kind, state (available, cooling, paused, held), slots in use, current task ids |
| `/limits` | Each destination: remaining session and weekly percent and reset times from a trusted report, its age; otherwise "unknown". Never estimated figures. |
| `/approvals` | Draft decisions and disclosure waits; disclosures say "approve locally" |
| `/cancel <task>` | Cancel requested or cancelled, with cascade count |
| `/pause` / `/resume` | Stops or resumes new dispatch; in-flight attempts finish |
| `/history` | Recently ended tasks, at most 15 |

Pause is durable (`telegram_state.paused`, read by the scheduler before launching), so a
restart keeps it.

## Callbacks
`callback_data` is at most 64 bytes (Bot API). Formats:
- `a:<request id>:<code>` and `r:<request id>:<code>`: approve or reject a **review request
  that is open, unexpired, for the current version, and whose local presentation completed**.
  **Presentation is confirmed, not assumed (R4):** `draft show` opens the request, writes the
  presentation to the terminal and flushes it, and only then records `presented_locally_at`
  on the request (through the control socket: the client acknowledges after its write
  succeeded). Interrupted output, a broken pipe, `--output` and a failed presentation leave it
  unset, so Telegram refuses; local `draft approve` keeps its Phase 6 rules.
  Telegram never opens a request. A request whose acceptance needs `--override-review` is
  refused ("override locally"). Replays, stale and expired requests fail closed with a fixed
  reply. The owner's identity is the configured `owner_id`, reached only through the numeric
  allowlist.
- `c:<task id>`: cancel, the same as `/cancel`.
- Anything else, including any disclosure form, is refused and changes nothing.
Buttons appear on the "presented locally" message (below) and on started tasks (cancel).
Every callback is answered (`answerCallbackQuery`) so the client stops its progress bar.

## Notifications
Events: task started, draft ready, checks or review passed or failed, revision started
(round N of 2), waiting for your approval, presented locally (with approve and reject
buttons), failed, blocked (`awaiting_approval`, `policy_blocked`, `input_too_large`,
`content_damaged`, `no_destination`), cancelled, goal finished.
- **Source:** the scheduler cycle compares each task's status text with the last one
  notified (`telegram_notified`), inside the cycle's own transaction, and queues events.
  Nothing is inferred from draft content.
- **Grouping and throttling:** events are grouped per goal over a 10-second window into one
  message. Approvals, failures and blocks are sent at the end of that window; progress events
  at most once a minute per goal. Beyond 30 messages an hour, further events become one
  hourly summary ("N updates, see /tasks"). Delivery stays under one message per second to
  the chat (Bot API FAQ).
- **Format:** plain text, no parse mode (no markup injection), short lines with a status
  emoji, task ids shortened to 8 characters, verification shown as "checks passed",
  "review 5/5 criteria passed", "not reviewed" or "review overridden", and revision progress
  as "round 1 of 2". Example:

  ```
  ✅ Draft ready · task 3f9a12c0
  Review: 5/5 criteria passed (independent)
  Waiting for your approval. Review it locally: talos draft show 3f9a12c0
  ```
- **Never:** draft text, corrections, criteria text, goal text, reviewer replies, digests
  beyond the 12-character code on a presented request, file paths or grant ids.

## Transport
- `TelegramTransport` protocol: `get_updates(offset, timeout) -> tuple[Update, ...]`,
  `send(chat_id, text, buttons) -> None`, `answer_callback(id) -> None`.
- **Simulated (default):** in-process. Tests drive it directly; `talos serve` in simulated
  mode can attach it to the terminal (`--console`), so the owner can try a full conversation
  without Telegram.
- **Bot API (disabled by default):** `python-telegram-bot` 22.8 (already locked; Bot API
  10.0 surface) used only as an HTTP client: `Bot.get_updates` with long polling
  (timeout 50 s, `allowed_updates = ["message", "callback_query"]`), `send_message`,
  `answer_callback_query`. Its `Application` framework is not used. Enabling needs
  `[telegram] transport = "bot-api"`, a token file, and the owner's explicit approval before
  first use. On start it calls `getWebhookInfo` and refuses if a webhook is set (it never
  deletes one itself). Tested only against an injected fake HTTP layer; no test contacts
  Telegram.
- **Token:** `[telegram] token_file`, a 0600 file under the config root, outside the
  repository and the state root (so backups never contain it). Read once by the transport;
  never logged, printed, put in an exception or in health. Its `repr` is hidden.

## Reliability
- **Polling offset:** stored in `telegram_state.offset`. Each update is processed in one
  transaction: receipt (update id, kind, outcome), effect, queued reply, `offset = id + 1`.
  The next `getUpdates` passes the stored offset, which is what confirms updates to Telegram.
  Unconfirmed updates are kept by Telegram for at most 24 hours, so an outage longer than
  that loses messages; health shows the last successful poll.
- **Deduplication:** the receipt's primary key is the update id. A duplicate repeats the
  stored reply id, never the effect.
- **Outbox (R3):** replies and notifications are structured rows in `telegram_outbox`: chat
  id, a template kind from a closed set and its parameters (ids, enums, counts, times, as
  validated JSON), created at, sent at, attempts. The text is rendered at delivery time and
  never stored. Incoming message text is never persisted in messaging tables. The sender delivers in order. On `RetryAfter` it
  waits the given seconds; on network errors it backs off exponentially from 1 to 60
  seconds; on `Forbidden` or `BadRequest` it marks the message failed and records it in
  health. A crash after sending but before marking can send one message twice (at least
  once); this is documented.
- **Duplicate execution after a crash:** none. Task creation is exactly once (above);
  attempts follow the existing journal (interrupted attempts wait for the owner).
- **Length:** every text is at most 4,096 characters; longer lists are cut with "and N more".
- **Strangers:** wrong user, wrong chat or a non-private chat: no reply, no effect; the receipt
  stores only update id and `ignored`, so the offset advances and nothing about the sender
  is kept.

## Privacy
- Inbound text is untrusted data. Commands are parsed by fixed rules; no text is ever
  interpreted as approval, and no model output reaches a command.
- Outbound messages are built only from closed templates over ids, enums, counts and times.
  A privacy test scans every sent message against every stored content file.
- Disclosure approval and review overrides are local only (owner decisions, 2026-12-13).
- Messaging rows hold ids, closed values, counts and times; never message text, incoming or
  outgoing (R3).

## Retention
- Receipts: 7 days (Telegram keeps unconfirmed updates 24 hours, so older receipts cannot
  dedupe anything).
- Outbox: sent or failed rows after 7 days; notified-status rows with their task.
- Pruned by `state purge` and by `talos serve` once a day.

## Data (migration 0007)
| Change | Holds |
|---|---|
| `telegram_updates` rebuilt | update id, kind (`message`, `callback`, `ignored`), outcome, reply outbox id, received at |
| `telegram_state` | one row: offset, paused, paused at/by |
| `telegram_outbox` | chat id, template kind, parameters (ids, enums, counts, times), created, sent, failed, attempts |
| `telegram_notified` | task id, last notified status, at |
| `review_requests.presented_locally_at` | when local presentation completed (R4) |
The dual-messaging branch also used 0007; it stays on hold and unmerged.

## Telegram setup (R2)
`talos telegram setup [--config PATH] [--replace]`:
- prompts for the bot token with hidden input (`getpass`) and for the numeric user id and
  chat id; the token is never accepted as an argument or environment variable;
- checks the token's shape locally (`<digits>:<35 or more of [A-Za-z0-9_-]>`); it never
  contacts Telegram;
- writes `<config root>/telegram-token` with `O_EXCL`, mode 0600, owned by the current
  user, in the private config root (outside the repository and the state root, which
  `validate_roots` already guarantees); refuses an existing file without `--replace`;
- prints the `[telegram]` block to paste into the configuration (ids and the token file
  path, never the token) with `transport = "simulated"` kept;
- the transport later refuses a token file that is not a regular 0600 file owned by the
  current user in a private directory.
Live connectivity needs both `[telegram] transport = "bot-api"` and
`talos serve --live-telegram`; the owner authorizes the first live run separately.
Real AI providers are configured independently and stay disabled until the isolation gate.

## Phase 8 deployment contract (R5; full text in `phase-7-deployment-contract.md`)
- Start: `talos serve --config <file>`; one instance per state root (the existing locks).
- Stop: SIGTERM; clean shutdown within 35 seconds; systemd `TimeoutStopSec=45`.
- Health: `<state>/runtime/serve-health.json` (format version 1) and `talos health`.
- State added: tables above (in the database) and `<state>/runtime/`. Backups exclude
  `runtime/` entirely (a socket and a regenerated health file).
- Credentials: the token file under the config root, never under state, never in backups.
- Network: Telegram Bot API over HTTPS outbound only, and only in live `bot-api` mode.
- Restoring polling offsets: Telegram forgets confirmed updates, so an older restored offset
  replays nothing already confirmed; commands confirmed after the backup are lost. On the
  first start after a restore, TALOS sends one notice that state was restored and recent
  commands may need repeating.

## Testing
- End-to-end synthetic conversations through the simulated transport and simulated workers:
  `/task` to independent review to "waiting for your approval", local presentation, approve
  by button, dependents released, notifications along the way.
- Unauthorized users and chats, group chats, forged callbacks, disclosure callbacks.
- Crash and restart: between receipt and effect, after effect before send, during an
  attempt; restart repeats nothing and loses nothing redelivered.
- Rate limits and network failures with the fake HTTP layer.
- Privacy and credential leakage: no content, goal text or token in any message, health,
  log, exception or row.
- Full suite, ruff, format, strict mypy; one fresh independent review of the branch.

## Compatibility
- `quota-routing` is already in `phase-7`'s history; `/limits` reads its trusted reports and
  `/workers` its destination states.
- `dual-messaging` (d0fa0aa) was inspected, not merged: Phase 7 keeps its ideas of recording
  the receipt and the command in one transaction, strict id types and hidden text in `repr`.
  WhatsApp stays out.

## Out of scope
Real Telegram use, real providers, personal data, model planning, voice, attachments,
scheduled or recurring tasks, morning briefings, `/priority`, webhooks, any external
mutation.

## Owner decisions and refinements (2026-12-13)
- **D1:** private local control socket approved (Unix domain socket, strict permissions,
  peer uid check, fixed validated commands, no network listener, Phase 8 service account).
- **D2:** simulated workers only; three simulated destinations; Telegram transport and AI
  providers configured independently; real providers disabled until the isolation gate.
- **D3:** `restricted:` and `secret:` refused without storing content; `confidential:` may
  raise the configured default; synthetic data only.
- **R1:** runtime files in `<state>/runtime/`, with a test that a service restart keeps
  execution capacity.
- **R2:** `talos telegram setup` with hidden token input and private storage.
- **R3:** structured outbox records rendered at delivery; no message text persisted.
- **R4:** Telegram approval needs a completed local presentation, not just an open request.
- **R5:** Phase 8 contract documented.
