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

- Back up the state root **except `<state>/runtime/`** (a socket and a health file that
  `talos serve` regenerates).
- **Never** back up the Telegram token. It lives in the configuration root (default
  `<config>/telegram-token`, mode 0600, the configuration directory private to the owner),
  never under the state root, so a state backup cannot contain it. Configuration backups
  must leave the token file out.
- Back up with the service stopped, or as Phase 8 decides for a consistent SQLite copy; the
  Phase 7 tables need nothing beyond the rest of the database.

## Restoring

- Restore the state root, then create no `runtime/` directory; `talos serve` creates it.
- **Phase 8 must** set the restore flag after restoring a database, before the first start:
  `UPDATE telegram_state SET restored_notice = 1 WHERE singleton = 1`. On the next start
  TALOS sends the owner one notice that state was restored and recent commands may need
  repeating, then clears the flag.
- Polling offsets after a restore: the restored offset may be older than what Telegram last
  confirmed. Telegram no longer holds confirmed updates, so nothing is processed twice;
  commands the owner sent after the backup was taken are lost, which the notice tells the
  owner. A restored receipt also stops an update from being processed twice if Telegram does
  redeliver it.
- Work that was running at backup time comes back as interrupted and is not rerun by itself.
- A Telegram reply that was queued but unsent at backup time is sent after the restore. It
  may describe an older state; every reply is ids and statuses only.

## Network

- Only in live `bot-api` mode: outbound HTTPS to the Telegram Bot API (long polling with
  `getUpdates`; no webhook). TALOS refuses to start polling if a webhook is set, and never
  deletes one.
- No inbound port and no listener other than the private Unix socket.
- Simulated mode makes no network connection.
