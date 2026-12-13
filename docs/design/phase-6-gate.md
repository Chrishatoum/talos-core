# Phase 6 design: owner approval and the draft workspace

Status: **approved by the owner, 2026-12-13, with five refinements (F1 to F5) now included.**
On 2026-12-13 the owner chose a local drafts folder with Git checkpoints (approach A), set
the requirements below, answered the five open decisions (D-051 to D-058) and authorized
implementation. SAFETY.md stays normative, and the isolation gate still blocks live providers and
personal data. Fake workers and synthetic data only.

## Intent
The owner decides what counts as done and what leaves the machine. Through the local CLI they
can:
- see the exact draft TALOS holds and what changed since the previous version;
- approve or reject that exact version, or edit it;
- open drafts in their own editor and keep their history in Git, without TALOS being needed
  to read them;
- see exactly what a waiting task would disclose, to whom, for what purpose and until when,
  and approve that separately.

Nothing in this phase sends, publishes or changes anything outside TALOS.

## Scope
**In:**
- Owner approval of drafts: durable, bound to the exact version presented, expiring, refusing
  replay and stale versions. It completes `independent_and_owner` (D-047) and gives the owner
  an "accept anyway" for drafts that failed review (Phase 5: "From Phase 6: accept").
- Owner rejection, recorded as a decision.
- Owner edits: an explicit import turns an edited file into a new version written by the
  owner. It is a new draft, never an approval.
- `draft show`, `draft diff` and an inbox of everything waiting for the owner.
- The draft workspace: a private folder per goal under the state root; a private Git
  repository per goal only where the owner authorizes checkpoints.
- Disclosure approval: a task waiting for a grant shows exactly what would be sent, and the
  owner's approval issues exactly the grants shown.
- An owner identity in the configuration, checked on every decision.
- Retention and deletion that cover workspace files and Git history.

**Out:**
- Telegram (Phase 7), live providers, personal data and external actions of any kind.
- Owner notes sent back to the writer with a rejection (the owner can edit instead).
- Editing a draft after a downstream work task has started from it.
- Deleting one draft out of Git history (the unit of deletion is the goal's workspace).
- A command that starts the scheduler (D-033 still holds).

**Anti-goals.** The phase has failed, even with passing tests, if any of these happens:
- an approval covers bytes other than those presented, or works twice, or after expiry;
- an owner edit is treated as approved, or keeps an earlier verification or approval;
- a draft approval issues a grant, or a disclosure approval accepts a draft;
- a grant is issued that the presentation did not show;
- a workspace repository gets a remote, or TALOS pushes, fetches or runs hooks or filters;
- draft text reaches a database row, a log, a commit message or the code repository;
- untrusted draft bytes are printed raw to the owner's terminal.

## Owner requirements (2026-12-13)
| # | Requirement |
|---|---|
| R1 | Workspace: a separate private Git repository under the state root; no remotes, automatic publishing or link to `talos-core`; checkpoints only where explicitly authorized; the content store stays authoritative; `draft show` and `draft diff` remain available in the CLI. |
| R2 | Editing: changing a file approves or submits nothing; an explicit command imports the edit as a new owner-authored version; earlier verification and approval never carry over; the original draft and its history are kept. |
| R3 | Approval: approve, reject or edit the exact version presented; show what changed since the previous version; stale, expired and replayed approvals fail; approval releases waiting dependents on the next scheduler cycle. |
| R4 | Privacy: draft approval and disclosure approval stay separate; show exactly what would be disclosed, to whom, for what purpose and until when; retention and deletion cover Git history. |
| R5 | Scope: local CLI, fake workers and synthetic data only. |
| R6 | An owner edit is a new draft, not an automatic approval; the owner can edit, reconsider and approve separately. |

## Owner refinements (2026-12-13)
| # | Refinement |
|---|---|
| F1 | Review tasks depend on the writer but are not downstream work: their execution never blocks an edit. Only a started downstream **work** task does. |
| F2 | Approving a draft whose review failed, was inconclusive or incomplete needs an explicit `--override-review`; the reason is shown and the override is recorded permanently; such a draft is never described as verified. |
| F3 | Workspace deletion survives a crash: pending cleanup is persisted with the purge or delete and retried on restart, so no private repository is forgotten. |
| F4 | A checkpoint holds exactly the bytes recorded in the content store, even if an editor changes the file during import; a failed checkpoint is retried without creating another owner version. |
| F5 | An approval fails if the proposed grants' expiry has passed, even while the presentation itself is still valid. |

## Approaches
**Draft workspace (owner's choice: A).**
- **A. A local drafts folder with Git checkpoints.** Drafts are written as files the owner can
  open, diff and edit with ordinary tools; history lives in Git. Chosen: the owner wants their
  editor and history without depending on TALOS.
- B. No files; `draft show`, `draft diff` and an edit command only. Rejected: no editor, no
  history outside TALOS.

**How an owner edit becomes a version** (my call).
- **Chosen: an owner version is an attempt of origin `owner`.** It gets the next attempt
  number, an artifact row and a `previous_draft` source pointing at the version it was edited
  from, but no disclosure decision and no attempt budget. Every Phase 5 rule keyed on attempt
  ids then applies unchanged: one verification per version, invalidation by a newer version,
  binding of verdicts and approvals to the exact version, and lineage (the original writer's
  vendor stays a contributor through `previous_draft`).
- Rejected: a separate versions table. Every Phase 5 query and constraint would need a second
  kind of version id, which is where mistakes would hide.

**When an approval request exists** (my call).
- **Chosen: a request is opened when the owner is shown the version** (`draft show`), and it
  expires 24 hours later. The approval must name that request and a confirmation code from
  the version's digest. "The exact version presented" is then literally what was presented.
- Rejected: opening a request when the task starts waiting. It would expire while nobody
  looked, and approving it would not prove the owner saw the version.

**Git** (my call). The system `git` binary, run with a fixed argument list and an isolated
environment. No new Python dependency. Using an external program is a dependency with risk
under CLAUDE.md, so it is listed for the owner's approval below.

## Owner identity and checks
- The configuration gains `owner_id` (a `Name`). Without it, every gate command refuses.
- Every decision checks that the configured owner is the owner of the task's goal
  (`goals.owner_id`), and records `decided_by`. A mismatch refuses with a fixed message.
- The CLI runs as the local user who can read the 0600 configuration file; that is the
  authentication. Gate commands, like every owner command, run while TALOS is stopped.

## Versions
- A task's versions are its successful attempts in attempt order, numbered v1, v2, … for
  display. Provider attempts and owner attempts share the numbering.
- `executions.origin` is `provider` or `owner`. An owner attempt has `destination_id` and
  `vendor` both `owner` (reserved: the registry refuses a destination or vendor with that name),
  no `decision_id`, state `finished` and status `success`. It never counts against the attempt
  budget, and it is never reconciled, routed or shown as a destination.
- The current version is the highest-numbered successful attempt (unchanged from Phase 5).

## Showing a draft
- `talos draft show <task> [--version N] [--output FILE]`:
  - prints a header: task, goal, version, author (provider destination or "you"), digest
    (first 12 characters as the confirmation code), label, verification result, acceptance;
  - prints the diff from the previous version (unified, from `difflib`), then the draft;
  - neutralizes terminal control characters: every C0 control except newline and tab, every C1
    control and DEL are shown as `\xNN`. Non-UTF-8 bytes are shown as `\xNN` too;
  - `--output FILE` writes the exact bytes to a new file (never overwrites) instead;
  - for the current version of a task waiting for the owner, opens a review request (below)
    and prints its id, code and expiry. An older version never opens one.
- `talos draft diff <task> [--from N] [--to M]`: the same sanitized unified diff, default
  previous → current.
- `talos review inbox`: every task waiting for the owner (draft decisions and disclosure
  approvals), with goal, task, status and any open request with its expiry. Ids, statuses and
  times only; never draft text.

## Approving and rejecting drafts (R3)
**Which drafts wait for the owner:** acceptance `awaiting_owner`, `review_failed`,
`review_inconclusive` or `review_incomplete`.

**Review requests** (`review_requests`): request id, task, version (execution id), digest,
presented at, expires at (24 hours), state `open`, `approved`, `rejected`, `expired` or
`superseded`, decided at and decided by. At most one open request per task (a partial unique
index). Presenting again while one is open returns the same request.

**`talos draft approve <request> <code> [--override-review]`** succeeds only if, in one
transaction:
- the request is `open` and not past `expires_at` (otherwise it is marked `expired` and the
  command fails);
- `code` equals the first 12 characters of the request's digest;
- the version is still the task's current version and its content is intact;
- the task is still waiting for the owner;
- the configured owner owns the goal;
- when the acceptance is `review_failed`, `review_inconclusive` or `review_incomplete`,
  `--override-review` is given (F2). Without it the command fails and names the reason; with
  it on any other acceptance it also fails, so an override is never recorded by accident.

It then sets acceptance `accepted`, marks the request `approved`, and records the decision and,
for an override, `override_reason` (the acceptance it overrode) on the request permanently.
`draft show` prints the review outcome and, for such a draft, that approving needs
`--override-review`.
The next scheduler cycle sees an accepted draft, so dependents stop waiting
(`dependency_unverified` clears) with no further command (R3). A second approve of the same
request fails because it is no longer open (replay).

**`talos draft reject <request> <code>`**: the same checks; marks the request `rejected`. The
task keeps waiting for the owner: the rejection is a recorded decision, not an end state, so
the owner can edit, retry, abandon, or later present and approve the same version again
(R6: reconsider). Approving a rejected version always needs a fresh presentation and request:
the rejected request is decided and can never be approved. Status: "Rejected by you: your
decision".

**Supersession:** a new version (a revision or an owner import), and cancelling or abandoning
the task, mark every open request of the task `superseded` in the same transaction. Approving
a superseded request fails (stale).

**Retry after a rejection:** `task retry` on a rejected draft starts one owner revision, as it
does after `review_failed` (I-055): the writer gets the rejected version as its previous draft,
with no corrections. No automatic round is spent.

**Statuses after approval:**
- "Verified · approved by you" when an independent review of that version passed;
- "Approved by you · review overridden" after an override (F2);
- "Approved by you · not verified" otherwise (a level below `independent`).
A draft is never shown as verified unless an independent review of that exact version passed.

## The draft workspace (R1)
**Layout:** `<state>/workspace/<goal_id>/<task_id>.md` (`.json` when the task's checks
declare JSON). Names are ids only. Each goal has its own directory, so unrelated goals never
share a repository, and deleting a goal's directory deletes its history.

**Checkpoint authorization:** `talos workspace authorize <goal>` and
`talos workspace revoke <goal>`, recorded in `workspace_goals` (goal, checkpoints on or off,
by, at). Only an authorized goal's directory is a Git repository. Without authorization the
directory holds plain files and nothing is committed. Revoking stops future commits; it does
not delete history (`workspace delete` does).

**Checkpoints commit stored bytes, never the working file (F4).** A commit is built with Git
plumbing from the content store: `hash-object -w --stdin` with the stored bytes, a temporary
index (`GIT_INDEX_FILE` in a private temporary directory) read from `HEAD`, `update-index
--cacheinfo`, `write-tree`, `commit-tree -p HEAD`, then `update-ref refs/heads/main <new>
<old>` (fails if `main` moved). The owner's working file and index are never touched by a
commit, so an editor writing during an import cannot change what is committed.
`workspace_commits` records each committed version (execution id, commit id). A version of an
authorized goal with no commit row is a pending checkpoint: `draft checkout` and
`talos workspace sync <goal>` commit pending versions in order, from the content store, and
never create a version.

**Writing files happens only on owner commands**, never from the scheduler, so TALOS never
writes over a file the owner is editing:
- `talos draft checkout <task>` writes the current version. If the file exists and differs
  from what TALOS last wrote there, it refuses (the owner has unsaved work), unless
  `--discard-edits` is given. It records the checkout base (task, version, digest) in
  `workspace_checkouts`. For an authorized goal it first commits every version not yet
  committed, in order, one commit per version, so the Git log holds the full history.
- Commits contain only the version's file, built as above; TALOS never commits other changes
  in the directory and never stages anything in the owner's index.
- Commit messages hold ids, the version number, the author ("TALOS" or "owner") and the
  digest prefix only. The committer is the fixed name `TALOS` with `talos@localhost`; no
  owner name or email.

**Path safety:** every workspace path is built from ids, resolved, and must stay inside
`<state>/workspace/`; TALOS refuses if any component of the path is a symbolic link, and opens
files without following links.

**Git safety:**
- `git init` with initial branch `main`. No remote is ever added.
- Every call: fixed argument list, no shell, `--no-pager`, a timeout, an environment of only
  `PATH`, `LC_ALL=C`, `GIT_CONFIG_NOSYSTEM=1`, `GIT_CONFIG_GLOBAL=/dev/null`,
  `GIT_TERMINAL_PROMPT=0` and `HOME` set to an empty directory under the workspace, plus
  `-c core.hooksPath=/dev/null -c commit.gpgsign=false -c core.fsmonitor=false
  -c protocol.allow=never`.
- Before every commit TALOS refuses if the repository has any remote, any `include`,
  `includeIf`, `filter.*` or `diff.*` configuration, or any `.gitattributes` file. The owner
  may change their repository, but TALOS then stops committing to it until it is clean.
- No `git` found: checkpoints are unavailable with a clear error; plain files still work.
- Git checkpoints are recovery tools, not a security boundary (ARCHITECTURE.md).

## Editing (R2, R6)
`talos draft import <task>` reads `<state>/workspace/<goal>/<task>.<ext>` and:
- refuses unless the task is a work task in `draft_ready`, the file differs from its checkout
  base, the base is still the current version (otherwise "the draft changed since you checked
  it out"), and the bytes are non-empty and at most 1 MiB;
- refuses if any downstream **work** task has started an attempt (it may have used the old
  version). Review tasks are not downstream work: a completed or running review never blocks
  an edit (F1);
- in one transaction: writes the bytes to the content store, creates the owner attempt
  (origin `owner`, next attempt number) with an artifact row and a `previous_draft` source
  pointing at the base version, invalidates every earlier verification of the task, marks
  open review requests `superseded`, cancels an open review task of the old version (pending:
  cancelled; running: cancel requested, its reply settles as stale), and sets acceptance
  `drafting`;
- labels the owner version with the base version's label. `--classification` may raise it,
  never lower it;
- reads the file once; the bytes read are the bytes recorded, and the checkpoint commits the
  recorded bytes from the content store (F4). The checkout record's `written_digest` becomes
  the imported digest, so a later change to the file is treated as unsaved owner work;
- for an authorized goal, commits the owner's checkpoint after the import commits. If that
  commit fails, the version stays pending and `workspace sync` retries it (F4).

The original version and every earlier one stay in the content store and in Git (R2).

**After an import, the owner version goes through the task's own level** (decision for the
owner, below): structure checks at `checks` and above, independent review at `independent`
and above. Two things differ from a provider version:
- **It always ends waiting for the owner** ("Your edit · awaiting your approval"), at every
  level, even `none`. An edit is never approved by being made (R6).
- **A failure never starts an automatic revision.** A failed check or failing verdict ends
  `review_failed` and waits for the owner, so no writer overwrites the owner's text unasked.

## Disclosure approval (R4)
A task waiting with `awaiting_approval` names the destination it waits for.

**`talos disclosure show <task> [--grant-hours N]`:**
- rebuilds the exact request the scheduler would send to that destination (same
  `build_request`, purpose `execution` or `review`);
- prints the destination id, its kind (local or cloud) and vendor, the purpose, and each item:
  position, kind (instruction, criteria, input, draft under review, previous draft,
  corrections), label and digest, followed by its content (sanitized as above);
- prints the grants that approval would issue, computed by a new Sentinel function
  `required_grants(request, grants, now)` that shares the authorizer's matching rules:
  - for INTERNAL content, a standing grant per missing (domain, category) pair, stated plainly
    as "reusable for any INTERNAL <domain>/<category> content sent to <destination> for
    <purpose> until <time>";
  - for CONFIDENTIAL content, a single-use grant per item occurrence, bound to its digest;
- grant expiry: `--grant-hours`, default 24, at most 720 (30 days), shown as a local time;
- opens a disclosure request (`disclosure_requests` and `disclosure_request_items`): task,
  destination, purpose, a presentation digest over the item digests, labels and the proposed
  grants, grant expiry, presented at, expires at (24 hours), state and decision columns. It
  prints the request id and a confirmation code (the presentation digest's first 12
  characters).

**`talos disclosure approve <request> <code>`:** in one transaction, the request is open, not
expired, the proposed grants' expiry has not passed (F5: a one-hour grant presented and
approved two hours later fails, though the presentation lasts 24 hours), the code matches, the owner owns the goal, the task still waits for that destination,
and rebuilding the request gives the same presentation digest (otherwise stale). It then
inserts exactly the presented grants (ids derived from the request id), links them in
`disclosure_grants`, clears the task's `awaiting_approval` wait so the next cycle routes it
again (the wait otherwise persists, I-038), and marks the request approved.
**`talos disclosure reject <request> <code>`** records the refusal; the task keeps waiting.
An expired or stale disclosure request is shown again with `disclosure show`, which opens a
new one. Times are stored in UTC and shown in local time (Europe/Zurich).

**Separation:** draft commands never touch grants; disclosure commands never touch
acceptance. Each has its own tables, ids and codes, so a code from one is refused by the
other. Approving a disclosure is not a review of any recommendation (SAFETY.md).

## Retention and deletion (R4)
- A goal counts as ended for purging only when none of its work tasks waits for the owner
  (acceptance `awaiting_owner`, `review_failed`, `review_inconclusive`, `review_incomplete`)
  and none has an open review or disclosure request; today a task in `draft_ready` counts as
  ended even while it waits for the owner, which this fixes.
- Purging a goal also deletes `<state>/workspace/<goal_id>/`, Git history included.
- `talos workspace delete <goal>` deletes that directory at any time, after confirming the
  goal id twice on the command line (`--confirm <goal>`).
- **Deletion survives a crash (F3).** The purge or delete transaction inserts a row in
  `workspace_cleanups` (goal id, requested at; no foreign key, since the goal row may be gone).
  The directory is removed after the commit and the row deleted afterwards. Opening memory
  (every command and every start) retries every pending cleanup first, so a crash between the
  database change and the file removal never leaves a forgotten repository. Removing an
  already-missing directory counts as done. The content store copies remain
  until purge; the database keeps ids and digests only.
- Deleted files are not securely erased: copies may remain in free disk space, in snapshots
  and in backups (as for content today).

## Data (migration 0005)
| Change | Holds |
|---|---|
| `executions` rebuilt: `origin` (`provider`/`owner`), `decision_id` nullable, CHECKs tying origin, decision, destination and vendor | owner versions |
| `review_requests` | presented draft versions and their decisions |
| `disclosure_requests`, `disclosure_request_items`, `disclosure_grants` | presented disclosures, their items and the grants issued |
| `workspace_goals`, `workspace_checkouts` | checkpoint authorization; checkout base and what TALOS last wrote (digest) |
| `workspace_commits` | committed checkpoints (execution id, commit id) |
| `workspace_cleanups` | goal directories still to delete |
| `review_requests.override_reason` | the acceptance an approval overrode (F2) |

Rows hold ids, closed values, digests, counts and times only. The rebuild follows the 0004
procedure (`-- talos: foreign-keys-off`, checked before commit) and recreates the
`one_open_execution_per_task` index.

## Where the code goes
- `gate/requests.py`: pure rules (code matching, expiry, which acceptances wait for the owner,
  status wording for owner decisions).
- `gate/workspace.py`: workspace paths and the `git` runner.
- `gate/service.py`: the owner operations, composed from the stores, `nexus.requests` and
  Sentinel. Phase 7 will call the same service.
- `memory/approvals.py`: SQL for review and disclosure requests and owner versions.
- `sentinel/`: `required_grants`.
- `__main__.py`: the `draft`, `review`, `disclosure` and `workspace` commands.
- Boundaries: `sentinel`, `forge` and `council` import nothing from `gate`.

## Status
New writer statuses: "Verified · approved by you", "Approved by you · not verified",
"Rejected by you: your decision", "Your edit · checking", "Your edit · under review",
"Your edit · awaiting your approval". Waiting tasks show "Pending: awaiting_approval
(<destination>)" as today; the inbox adds whether a disclosure request is open.

## Owner decisions (2026-12-13)
1. **Owner edits are reviewed at the task's normal level,** with separate disclosure
   authorization, and are never revised automatically (D-052).
2. **Editing is refused once a downstream work task has started;** the version it relied on is
   preserved (D-053).
3. **Rejection is reversible;** approving a rejected version needs a fresh presentation and
   request (D-054).
4. **Expiry:** 24-hour requests, 24-hour default grants, 30-day maximum grants (D-057).
5. **The system `git` executable** with the restrictions above; no Python dependency (D-056).

## Risks and limits
- The owner's repository configuration is outside TALOS's control; TALOS refuses unsafe
  configuration rather than trusting it, and runs `git` with hooks disabled.
- Terminal sanitization covers control characters, not misleading Unicode (for example
  right-to-left overrides); `--output` gives the exact bytes for careful review.
- A standing grant issued from a disclosure approval also covers later INTERNAL content in
  the same domain, category, destination and purpose until it expires; the presentation says
  so, and `grants revoke-all` remains.
- Ubuntu is untested.

## Testing
- Approval: approve once; replay, wrong code, expired, superseded and wrong owner all fail
  and change nothing; approval survives a restart (a fresh process approves a request presented
  by another); dependents start on the next cycle; a waiting approval holds no execution slot.
- Rejection and reconsideration; approve after `review_failed` reads "Approved by you · not
  verified".
- Refinements: editing after a completed independent review succeeds (F1); approving a failed
  review without `--override-review` fails and with it records the override and never reads
  verified (F2); a crash between purge and directory removal is cleaned up on restart (F3); a
  file changed during import leaves the checkpoint equal to the stored bytes, and a failed
  checkpoint is retried without a new version (F4); an expired proposed grant fails approval
  inside a valid presentation (F5).
- Edits: import makes a new owner version with lineage, invalidates verification and open
  requests, cancels the old review task, never approves, never revises automatically; import
  is refused on a stale base, after a dependent started, on an empty or oversized file, and
  for a lowered classification.
- Workspace: no remote ever; refusal on a remote, filters, includes or `.gitattributes`;
  hooks never run (a hook that would write a marker file stays silent); only the written file
  is committed; commit messages hold no draft text; checkout refuses to overwrite edits;
  unauthorized goals get files but no `.git`.
- Disclosure: the presentation lists every item and grant; approval issues exactly those
  grants and clears the wait; a changed request is stale; draft and disclosure codes are not
  interchangeable; a restricted task never offers a cloud grant.
- Privacy: no draft text in rows, logs or commit messages; terminal escapes neutralized.
- Retention: a goal waiting for the owner is never purged; purge and `workspace delete`
  remove the goal directory and its history.
- Deliberate breakage checks for each guard above.

## Acceptance (PHASES.md)
| Criterion | Design answer |
|---|---|
| Approval survives restart | requests and decisions are rows; tested across processes |
| Replay and stale approvals fail | single-use requests, supersession, expiry, digest codes |
| Pending approval uses no execution slot | waiting tasks are not running; tested with capacity 1 |
| User can see exact draft | `draft show`, `--output`, workspace files |
