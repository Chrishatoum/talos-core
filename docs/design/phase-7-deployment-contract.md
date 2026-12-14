# Phase 7 deployment contract for Phase 8

Status: written for Phase 7 Task 12 (owner refinement R5). It states what `talos serve`
does so that the separate Phase 8 worktree (service account, backup and restore) can rely on
it. Where Phase 8 must act, the item says **Phase 8 must**.

## Starting

- Command: `talos serve --config <file>` (or `TALOS_CONFIG`). Simulated workers only; the
  configuration must say `[runtime] mode = "simulated"` (the default).
- Telegram transport: `simulated` by default. Live Telegram needs **both**
  `[telegram] transport = "bot-api"` **and** `talos serve --live-telegram`; either alone
  refuses to start (exit 2). The first live run needs the owner's separate authorization.
- `--console` reads owner messages from the terminal (simulated transport only). A service
  manager never passes it.
- One instance per state root. The database lock (`<state>/memory/lock`) and the run ledger
  locks refuse a second instance. The control socket is no lock: a stale socket file left by
  a crash is removed at start, after the locks are held.
- Exit codes: 0 after a clean stop; 1 if a component stopped by itself (the service shuts
  down instead of running half-alive) or the state cannot be used (for example a state path
  too long for the control socket); 2 for a configuration error.

## Stopping

- SIGTERM or SIGINT starts a clean shutdown:
  1. Polling, the outbox sender and the notifier stop at once, also while the sender waits
     out a Telegram rate limit or network backoff; health shows `"state": "stopping"`.
  2. Work already running gets up to **30 s** to finish (`IN_FLIGHT_WAIT`). Work still
     running then is stopped and its attempt is recorded as interrupted. TALOS never reruns
     an interrupted attempt by itself; the owner decides with `talos task retry`.
  3. Queued Telegram replies get up to **5 s** to send (`OUTBOX_FLUSH`), cut short by a rate
     limit or outage. Unsent replies stay in the outbox and are sent after the next start;
     changes during the stop are announced after the next start.
  4. The control socket is removed, health shows `"state": "stopped"`, and the database is
     closed.
- A clean stop takes at most **35 s**. **Phase 8 must** allow more: systemd
  `TimeoutStopSec=45` is the agreed value.
- A second SIGTERM or SIGINT forces the stop: running work is stopped at once and the outbox
  is not flushed. Durable state stays consistent either way (each Telegram update and its
  effect commit together).
- `SIGKILL` and power loss are covered by the same recovery as a crash: on the next start the
  update that was being processed is either fully recorded or not at all, and Telegram
  delivers any unconfirmed update again.

## Runtime directory

`<state>/runtime/`, created by `talos serve`, mode 0700, owned by the service user.

| File | Mode | Contents |
|---|---|---|
| `control.sock` | 0600 | Unix domain socket for owner commands (present only while running) |
| `serve-health.json` | 0600 | Health fields below; rewritten atomically |

Runtime files never go in `<state>/runs/`: the run ledger treats any unexpected entry there
as an unreadable run and holds all execution capacity (R1).

The control socket:
- accepts a connection only when the peer's uid equals the service's uid
  (`LOCAL_PEERCRED` on macOS, `SO_PEERCRED` on Linux);
- accepts only fixed request types with exactly the expected, validated fields (owner
  commands: `draft show/diff/approve/reject`, `disclosure show/approve/reject`,
  `review inbox`, `task cancel/retry/abandon`);
- has no network listener of any kind.

Under a dedicated service account the owner runs these commands as that account (for example
`sudo -u talos talos draft show <task> --config <file>`), so the uid check holds. With the
service stopped, the same commands open the database directly.

The state path must keep `<state>/runtime/control.sock` within 100 bytes (macOS caps a socket
path at 104). A longer state path refuses to start.

## Health

`<state>/runtime/serve-health.json`, written at start, every 15 s, and at each state change.
`talos health --config <file>` prints the fields and exits 0 only when the service is
`running` and the file is at most 60 s old.

Format version 1:

| Field | Type | Meaning |
|---|---|---|
| `format` | int | Always 1 for this layout |
| `pid` | int | Process id of `talos serve` |
| `state` | string | `running`, `stopping` or `stopped` |
| `started_at` | ISO 8601 | Start time (UTC) |
| `updated_at` | ISO 8601 | Last write (UTC) |
| `runtime` | string | `simulated` |
| `telegram` | string | `off`, `simulated` or `bot-api` |
| `paused` | bool | Whether new dispatch is paused (`/pause`) |
| `in_flight` | int | Attempts running now |
| `outbox_pending` | int | Replies waiting to be sent (-1 if unreadable) |
| `last_poll_ok_at` | ISO 8601 or null | Last successful Telegram poll |
| `last_poll_error_at` | ISO 8601 or null | Last failed Telegram poll |

The file holds no content, ids of tasks or goals, chat ids, or tokens. A new field may be
added within format 1; a removed or changed field raises the format number.

After at least a week without updates, Telegram numbers the next update at random, possibly
below the stored offset. When no update has arrived for 6 days, TALOS polls without an offset
(the earliest unconfirmed update) and continues from Telegram's new numbering.

Telegram keeps an unconfirmed update for only 24 hours. If `last_poll_ok_at` is older than
that, messages sent during the outage are lost; a monitor should alert well before.

## State added by Phase 7

In the database (migration 0007):

| Table | Holds | Retention |
|---|---|---|
| `telegram_updates` | update id, kind, outcome, reply id, received time. No text, no user or chat ids | 7 days |
| `telegram_outbox` | chat id, template name, structured parameters (ids, statuses, counts), times | sent or failed rows: 7 days; unsent rows are kept |
| `telegram_state` | next polling offset, pause flag, restore-notice flag | kept |
| `telegram_notified` | last notified status per task | deleted with the task |
| `review_requests.presented_locally_at` | when a draft was fully shown locally | with the request |

`talos serve` prunes messaging records once a day; `talos state purge` also prunes them.
Messaging tables never hold incoming message text or draft content.

## Backups

Implemented by Phase 8 (`talos backup`; integration with Phases 6 and 7, P8-07 to P8-10).

- A backup covers `memory/`, `runs/`, `work/` and `workspace/`: drafts, unimported edits in
  the goal workspaces and the authorized Git checkpoint history. It leaves out the whole of
  `<state>/runtime/` (the control socket and the health file, which `talos serve` creates
  again) and the lock files.
- A backup refuses while `talos serve` runs: the service holds the database lock. Stop the
  service first.
- Every captured file and folder must be owner-only. Goal workspaces whose Git files were
  written before the owner-only umask make a backup refuse, before it takes its maintenance
  hold, with the message to run `talos workspace repair <goal>`. The repair changes only
  permissions; contents and history are kept.
- **Never** back up the Telegram token. It lives in the configuration root (default
  `<config>/telegram-token`, mode 0600, the configuration directory private to the owner),
  never under the state root, so a state backup cannot contain it. Configuration backups
  must leave the token file out.

## Restoring

Phase 8 restores **only into sealed quarantine** (`talos restore` publishes the verified,
still-encrypted archive with a quarantine marker). There is no activation: nothing is
extracted into a live state root, and `talos serve`, the control socket and every owner
command refuse a state root that is in maintenance or quarantine. Phase 8 therefore never
sets `restored_notice` and never polls Telegram from restored state.

A future live activation (not built; needs its own design and the owner's approval) must,
offline and in this order, before `talos serve` runs on restored state:

1. **Revoke** every restored grant; **supersede** every open review and disclosure request;
   block dispatch of restored work, including accepted dependents; keep holds and decisions
   as history. Running work comes back interrupted and is never rerun by itself.
2. **Drop the restored outbox**: mark every unsent reply as failed without sending it. It
   describes the past, and buttons in it name superseded requests.
3. **Draw a fresh Telegram boundary** without executing anything:
   - Telegram keeps unconfirmed updates for up to 24 hours, so commands and button presses
     the owner sent after the backup can still be waiting. The restored offset may be older
     than what Telegram last confirmed, and a restored receipt table does not know them.
   - First clear the restored polling offset. It may be higher than a new random id
     Telegram chose after a quiet week, which would hide waiting updates from the discard.
   - Fetch the waiting updates with short `getUpdates` calls **without an offset** (the
     earliest unconfirmed update first) and record each one as a discarded receipt (update
     id and kind only, never text). Do not dispatch any of them.
   - Confirm them by calling `getUpdates` with an offset one above the highest id seen.
     Repeat until a call returns nothing; updates that arrive meanwhile are discarded the
     same way.
   - A negative offset alone is not enough: it forgets older updates but still returns the
     latest one, which stays unconfirmed until a higher offset is sent. That update must be
     recorded as discarded and confirmed like the rest.
   - Store the new boundary (one above the highest confirmed id) as the polling offset. Never
     move it backwards past a confirmed update. If no update was waiting, leave the offset
     unset: the next poll asks without an offset, and anything it returns was sent after the
     discard finished.
4. Only then set `restored_notice = 1`. On the next start TALOS sends the owner one notice
   that state was restored and that recent commands must be repeated, then clears the flag.

If any step cannot be completed, the state stays in quarantine.

## Network

- Only in live `bot-api` mode: outbound HTTPS to the Telegram Bot API (long polling with
  `getUpdates`; no webhook). TALOS refuses to start polling if a webhook is set, and never
  deletes one.
- No inbound port and no listener other than the private Unix socket.
- Simulated mode makes no network connection.
