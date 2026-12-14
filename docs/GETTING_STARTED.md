# Owner checklist: first milestone

1. Create a new private repository named talos-core. Extract the blueprint into its root; commit only the specification files.
2. Use your existing development machine first. You do not need a dedicated Linux server, Telegram bot token, cloud credentials, real documents or paid APIs for Phase 0.
3. Install Git, Python 3.12+, uv and Claude Code via official instructions if not already available. Authenticate Claude Code interactively only if needed for development. Do not place credentials in project files.
4. Open Claude Code at the repository root and paste the prompt below.
5. Review tests and changes before passing Phase 0. Do not onboard your personal vault or turn on background services yet.
6. Later, provision a dedicated Linux host and privately install the other provider CLIs, Telegram bot and local-only data storage as their phases become relevant. Verify provider eligibility and privacy controls before connecting actual data.

## First prompt for Claude Code

Read README.md, CLAUDE.md and every file in docs/. Implement Phase 0 only. Security and privacy take priority over functionality. Use synthetic fixtures, fake provider adapters, no live credentials and no personal data. Enforce separate storage roots and default-deny privacy classification checks. Show your plan, implement, run tests, report limitations and update docs/PROGRESS.md. Do not advance until I review the milestone.

## Owner review checklist
- Does the application repository contain only code, configuration templates, docs and synthetic fixtures?
- Are vault/state/secrets paths outside the checkout?
- Are unknown and restricted data denied for cloud processing?
- Are tests reproducible without real credentials?
- Has Claude accurately reported what is implemented vs merely planned?

Only one GitHub repository is needed: talos-core. Do not create a remote talos-vault or separate dashboard repository.

## Durable state
TALOS keeps goals, tasks, attempts, decisions and disclosure grants in a SQLite database
under the state root (`memory/talos.db`), with task text and drafts as private files in
`memory/content/`. These commands need TALOS stopped (they refuse while it holds the lock)
and take `--config <config>`. None starts work or creates a grant.

- `python -m talos state check` prints the schema version, pending migrations, integrity
  problems and any damaged content digests, and exits 1 on a problem or damage. It opens
  the database read-only and creates and changes nothing.
- `python -m talos state list` first marks unfinished attempts interrupted, then lists
  unfinished and interrupted tasks (ids and states only). An interrupted attempt may or
  may not have run and read its input. Nothing resumes it.
- `python -m talos state purge` removes content 30 days and history 180 days after a goal has
  ended (every task has a draft, failed or was cancelled). Goals with unfinished or
  interrupted tasks are never removed, and neither are spent or revoked grant ids. Deleted
  content is not securely erased.
- `python -m talos grants revoke-all` revokes every usable grant in current active state.
  Revoking grants alone is not a safe restore procedure. Use the sealed quarantine
  described in [DEPLOYMENT](DEPLOYMENT.md); no restore activation is currently supported.

If the database is damaged or missing beside leftover files, TALOS stops and repairs nothing:
keep the damaged state intact and follow the sealed quarantine procedure in
[DEPLOYMENT](DEPLOYMENT.md). Do not delete initialization markers or move an old database
into active state: that discards permission history and may revive old authorizations.

## Tasks, goals and destinations
These commands also need TALOS stopped, take `--config <config>`, start no work and create no
grant. Output holds ids, roles, states, reasons and destinations only.

- `python -m talos goal show <goal id>`: one line per task with its status, for example
  `Pending: awaiting_approval (fake-cloud)`, `Cancelling`, or `Cancelled · destination held`
  (the attempt's destination has a run whose cleanup is unconfirmed; see "Releasing a held
  run" below).
- `python -m talos task retry <task id>`: a failed or interrupted task returns to pending with
  one more attempt (at most 10). Its next attempt needs a fresh disclosure check, so a spent
  single-use grant must be granted again. Nothing is retried without this command.
- `python -m talos task abandon <task id>`: ends a failed or interrupted task; tasks that
  depend on it are cancelled.
- `python -m talos task cancel <task id>` and `goal cancel <goal id>`: cancel unfinished work
  and everything that depends on it. Finished drafts and attempt history are kept.
- `python -m talos destination clear <destination id>`: removes a pause left by an
  authentication error or a rate limit that gave no delay, and records who cleared it, when,
  and what the pause was.

## Local draft and disclosure review
Configure `owner_id` and use only synthetic content until the isolation gate is passed.
`draft show`, `draft diff`, `draft approve`, `draft reject`, `disclosure show/approve/reject`,
`review inbox` and `task cancel/retry/abandon` also work while `talos serve` runs: they reach
it through its private control socket. `draft checkout/import` and `workspace` need TALOS
stopped.

- `python -m talos draft show <task id>` shows the exact presented version, diff and sanitized
  bytes, and opens a 24-hour review request.
- `python -m talos draft approve <request id> <code>` approves that exact version; use
  `--override-review` only when the failed/incomplete review explicitly requires an override.
- `python -m talos draft reject <request id> <code>` records rejection without approving.
- `python -m talos draft checkout <task id>` writes the current stored version to the private
  workspace; `draft import <task id>` records an owner-edited file as a new version.
- `python -m talos disclosure show <task id>` shows exactly what a grant would disclose;
  `disclosure approve` and `disclosure reject` decide that presentation separately.
- `python -m talos workspace authorize <goal id>` enables private Git checkpoints;
  `workspace sync`, `workspace revoke` and `workspace delete <goal id> --confirm <goal id>`
  manage workspace history. Git writes owner-only files. A goal workspace created before
  that change makes `talos backup` refuse; `python -m talos workspace repair <goal id>`
  makes it owner-only and keeps its contents and history.

## Running TALOS with simulated Telegram (Phase 7)
Simulated workers and the simulated Telegram transport only; nothing contacts Telegram or a
provider.

1. Add `owner_id` and a `[telegram]` section with your numeric user id in both
   `allowed_user_ids` and `allowed_chat_ids`, and a `[telegram.submission]` section (label of
   at least `internal`, a registered domain and category, 1 to 8 criteria, review level).
   `config.example.toml` shows every field.
2. `uv run python -m talos serve --console --config <config>` starts TALOS. Type `/help`,
   `/task <synthetic text>`, `/status` and the other commands; replies appear as `TALOS>`
   lines. Buttons show as `press <data>`; type that line to press one.
3. In a second terminal, while TALOS runs: `talos review inbox`, `talos disclosure show` and
   `approve` for the simulated cloud reviewer, then `talos draft show <task id>`. Only after
   that full local showing does the Approve button work in the conversation.
4. `talos health --config <config>` shows whether it is running. Ctrl-C stops it cleanly
   (running work gets 30 seconds); a second Ctrl-C stops at once.

`talos telegram setup --config <config>` stores a bot token for later live use: it asks for
the token without echoing it and writes a private file in the configuration directory. It does
not contact Telegram. Live use needs `transport = "bot-api"` and `serve --live-telegram`, and
your separate authorization; see `docs/design/phase-7-deployment-contract.md`.

## Watching a synthetic run (offline preview)
`uv run python -m tests.tools.dashboard_preview talos-preview.html` replays five synthetic
scenarios with fake workers (parallel branches, a grant arriving, waiting for capacity, an
unavailable worker, cancellation) into one self-contained HTML file. Open it in a browser and
step through with the slider or the arrow keys. It shows the task graph, the worker chosen for
each task and why, waiting reasons, and cancellation and destination holds. It uses a
temporary state root, never your real state, vault or configuration, shows no task text, and
loads nothing from the network. It replays a finished run; it is not a live view.

## Releasing a held run
TALOS holds a destination when it cannot prove that a run's processes are gone: it then
refuses work for it as `busy`, also after a restart. Nothing releases it automatically, and
no release path signals a process. Phase 2 runs only fake programs.

1. Stop TALOS. The commands refuse to run while it holds the run records.
2. `uv run python -m talos runs list --config <config>` shows each held run and whether its
   process groups are `present`, `gone` or `unknown`.
3. If a group is present, look at it yourself (`ps -o pid,pgid,command -g <id>`). An id may
   have been reused by an unrelated program. End a process only if you know what it is.
4. `uv run python -m talos runs release <run id> --config <config>` succeeds only when every
   recorded group is gone. There is no override. In `released.log` beside the records,
   `cleanup_verified` means the groups were gone and the working directory removed;
   `released` means the run's record was removed too. A `cleanup_verified` entry without a
   `released` entry is not a completed release: check with `runs list`. If the command says
   the run was released but its completion could not be logged, the run is no longer held.
5. A record marked `released` without a recorded program group cannot be released by the
   command. The same applies to unreadable records. Both need manual inspection of the
   `runs` directory under the state root.

A check that a group is gone says nothing about a process that left the group.

If a release fails because the working directory cannot be removed (for example a file locked
with `chflags uchg`), the run stays held and nothing is logged. With TALOS stopped, inspect
`work/<run id>` under the state root, make it removable, and run the release again.

## The private review inbox (experimental, synthetic tasks only)

### Try it on a Mac

Double-click **Try TALOS.command** from this checkout in Finder. The launcher
uses this checkout's development environment, or the adjacent talos-core
environment when running in a sibling worktree. Otherwise it tries an offline
locked uv run. You can also use `uv run python -m tests.tools.phone_demo`.

The demo opens a local browser page with disposable sample data. Paste the
temporary inbox key from the demo terminal into the page. The key is separate
from your bot token. Select **Review sharing**, read the items and grant scope,
then choose **Allow sharing**. Open **Read draft** after the simulated review,
and choose **Approve draft** or **Reject**. The demo does not connect to a phone.
Ctrl+C in the demo terminal removes the temporary state.

### Alongside a running service

Both the service and inbox must use this version of TALOS and the same private
configuration. Start one service only. Never run two pollers against one bot.
Open a second private terminal and run:

```sh
uv run python -m talos.command.inbox --config <config>
```

Open http://127.0.0.1:8765 in a private browser window. Enter the random access
key shown in that terminal. Use only a trusted device. Anyone with the key and
access to that listener can read and decide pending items. It remains valid
until the inbox process stops. The page locks after ten idle minutes. Stop the
inbox with Ctrl+C to invalidate the key. No browser storage or Telegram message
is used to persist the key.

The listener binds only to the Mac's loopback interface. A phone cannot reach
that address directly. For phone testing use an authenticated private SSH tunnel
forwarding the phone's 127.0.0.1:8765 to the Mac's 127.0.0.1:8765. No tunnel is
installed or started here. Never publish this page, bind it to a LAN interface,
send the key in a chat or expose the TALOS control socket.

### Daily use

- Send `/start` for the menu and `/task` with synthetic text to submit work.
  Open **My tasks** or **Review inbox** to follow it.
- Sharing decisions stay in the private inbox. Check the destination, purpose,
  exact items and listed permissions. Choose an hour, day, week or 30 days.
  A reusable internal grant covers matching future items until expiry.
  Confidential grants remain single-use. Changing the duration supersedes the
  open request. No permission is issued until you confirm.
- Read drafts and diffs privately. Approve or reject there, or select
  **I’ve read it · decide in Telegram** and open **Review inbox** in Telegram.
  Failed reviews requiring overrides still need the local CLI.
- For a low-risk synthetic test setup, the existing owner-controlled
  `[telegram.submission]` setting `review_level = "independent"` accepts a
  passing independent review automatically. This applies to every new task
  under that configuration. Keep `independent_and_owner` for mixed work.
  Neither setting changes disclosure policy. The default stays unchanged.
