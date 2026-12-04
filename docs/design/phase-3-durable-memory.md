# Phase 3 design: durable memory

Status: **approved by the owner on 2026-12-01** with all four recommendations (D-024 to
D-027). No code is written. SAFETY.md stays normative.

## Intent
TALOS remembers goals, tasks, attempts and decisions, so that after a restart it can say what
finished, what was interrupted and which approvals are already used.

## Scope
**In:** a SQLite database with migrations; records of goals, tasks, dependencies, attempts,
events, artifacts, disclosure grants, policy decisions and provider observations; storage of
task text and drafts; reconciliation after restart; integrity checks; retention.

**Out:** planning, scheduling, retries and the full task state machine (Phase 4);
verification (Phase 5); review approvals and any approval interface (Phase 6); Telegram;
encryption and backups (Phase 8); real providers and personal data (isolation gate).

**Anti-goals.** The phase has failed, even with passing tests, if a restart makes a spent or
revoked grant usable; a provider can be called without a saved record of the attempt;
anything runs again on its own; content or error text appears in the database; unknown usage
is stored as zero; or a damaged database is silently replaced by an empty one.

## Owner decisions
The recommendation was chosen for each.

| # | Question | Recommendation | Alternative |
|---|---|---|---|
| 1 | Do unused grants survive a restart? | **Yes.** Phase 6 needs approvals that survive. It ends today's rule that a restart discards every approval, and makes the database a source of permission. | Keep only spent and revoked ids; unused grants are discarded on restart. Safer, but the owner approves again after every restart. |
| 2 | Where do task text and drafts live? | **Private files** beside the database, named by digest. | Inside the database (one transaction, but deleted content lingers in its pages and log); or nowhere (nothing can resume or be reviewed). |
| 3 | How long is data kept? | Content: **30 days** after its goal ends. History: **180 days**. Removed only by an owner command. Unfinished goals are never removed. | Other periods, or automatic removal at startup. |
| 4 | Which tables are created now? | Only those Phase 3 writes. `verifications` and `review_approvals` arrive with the phases that define their rules. This narrows "schema from ARCHITECTURE.md". | Create empty tables now and reshape them later. |

## Approaches
| Approach | Trade-off | Outcome |
|---|---|---|
| A. Standard library `sqlite3`, hand-written SQL migrations, a small store in `memory/` | No new dependency; the SQL is visible. Writes briefly block the event loop. | **Recommended** |
| B. `aiosqlite` | Keeps the loop free, but adds a dependency and a suspension point between authorizing and calling a provider, which the dispatcher forbids today. | Not recommended |
| C. SQLAlchemy and Alembic | Mature migrations, but two large dependencies for about nine tables. | Not recommended |

History is kept as current-state rows plus an append-only event table written in the same
transaction. Rebuilding all state from events was rejected as more machinery than one owner
needs.

## Parts
| Part | Responsibility |
|---|---|
| `memory/database` | Open, lock, check, migrate; the only module that imports `sqlite3` |
| `memory/migrations` | Numbered SQL files, applied in order |
| `memory/content` | Write, read, verify and delete content files |
| `memory/journal` | Record goals, tasks, attempts, outcomes and observations |
| `memory/grants` | Durable grant store behind an interface that Sentinel defines |
| `memory/recovery` | Reconcile unfinished work at startup |

Sentinel and the dispatcher depend on interfaces, not on SQLite.

## Data
| Record | Holds (ids, closed values, times, digests and counts only) |
|---|---|
| Goal | owner, domain, priority, label, text digest |
| Task | goal, role, label, requirement and criteria digests, state, attempt budget |
| Dependency | task, the task it waits for |
| Execution | task, attempt number, destination, state, outcome |
| Execution event | execution, sequence number, kind, byte count |
| Artifact | digest, size, label, producing execution, inputs |
| Disclosure grant | exact scope, expiry, state: usable, spent or revoked |
| Policy decision | allowed or reason code, destination, purpose, digests, grants used |
| Provider observation | destination, time, reported token counts and retry delay, each nullable |

- Every column is typed (`STRICT` tables) with checks on closed values. There is no free-text
  column.
- Labels are stored with the content they describe. A missing classification stays missing
  and is enforced as restricted. `SECRET` content is never stored.
- Observations hold only reported values. Any later estimate gets its own table.
- Cooldowns are recorded. Nothing acts on them until the router exists.

## Dispatch and transactions
Every dispatch belongs to a task. The order is:

1. Reserve capacity. `busy` still reads, spends and records nothing.
2. Read and check content.
3. **One transaction:** evaluate against saved grants, record the decision, spend single-use
   grants and create the execution as `calling`. A denial records only the decision.
4. Commit, then call the provider. If the commit fails, there is no call.
5. Write the draft file, then **one transaction:** outcome, events, artifact, observation and
   task state.

- Nothing suspends between the check and the call, as today. The deadline is read after the
  commit.
- If step 5 fails, the caller gets an error and no draft. The execution stays `calling` and
  becomes interrupted at the next start. The grant stays spent.
- The database makes repeats harmless: one execution per task and attempt number, at most one
  open execution per task, one event per sequence number. Saving the same outcome twice
  changes nothing; a different second outcome is refused.

## States
| Record | States |
|---|---|
| Execution | `calling` → `finished` (with the provider status) or `interrupted` |
| Task | `pending`, `running`, `draft_ready`, `failed`, `interrupted`, `cancelled` |

`draft_ready` means a draft exists. It does not mean the draft is correct. Phase 4 defines the
full state machine and extends these through a migration.

## After a restart
In one transaction, every `calling` execution and its task become `interrupted`. An
interrupted attempt **may or may not have run and read its input**. Nothing is called again,
no grant is returned and no state changes to success. Phase 3 has no command that resumes
work. Running it twice changes nothing.

Process cleanup is unchanged: the run records from Phase 2 stay in their own files and alone
decide which destinations are held. Phase 3 does not link them to executions.

## Durability, integrity and migrations
- WAL, `foreign_keys=ON`, `synchronous=FULL`, and `fullfsync` on macOS, so a committed spend
  is on disk before the call.
- One TALOS process at a time, enforced by a lock. Owner commands require TALOS to be stopped.
- Database and content sit under the state root, owner-only.
- At startup: integrity and foreign key checks, and a check that referenced content files
  match their digests. A failed database check stops TALOS; there is no automatic repair.
  A missing or altered content file blocks the work that needs it.
- Each migration runs in one transaction and records its number and checksum. An unknown newer
  version or a changed applied migration stops TALOS. There is no downgrade.
- Content is written and synced before the row that refers to it. Files with no row are
  removed at startup.

## Retention and redaction
- Task text and drafts exist only as content files. Provider events carry counts. Error
  messages are never read or stored, as today.
- The purge command removes expired content first, then expired history, and can be repeated.
- **Spent and revoked grant ids are kept for good**, so an id can never be used again.
- Purged content is deleted, not securely erased: copies may remain on disk or in backups.

## Owner commands
`state check` (integrity and schema version), `state list` (unfinished and interrupted work,
ids only), `state purge`, and `grants revoke-all`. None starts work or creates a grant.

## Risks this adds
- Anything running as your user, including a program TALOS starts, could create or revive a
  grant by editing the database. Nothing live may run before the isolation gate, and the gate
  must show that workers cannot reach the state root.
- Restoring an older copy of the database revives grants spent since the copy. Phase 8 must
  revoke all grants as part of any restore.
- Content is not encrypted by TALOS.
- Digests can confirm guesses about very short content.

## Testing
Synthetic fixtures in temporary directories only.

| Area | Cases |
|---|---|
| Migration | empty database, upgrade with data, failure midway, newer version, changed checksum |
| Restart | process killed before and after each commit; reconciliation run twice |
| Grants | spent and revoked stay so after restart; commit failure means no call; no id reuse |
| Integrity | corrupted database, broken reference, missing and altered content, second process |
| Duplicates | repeated create, event and outcome; conflicting outcome |
| Unknown usage | stays null through save and load |
| Redaction | synthetic marker text appears in no database or log file bytes |
| Retention | boundaries, unfinished work kept, repeated and interrupted purge |

No new dependencies. Developed on macOS; **Ubuntu remains unverified**.

## Acceptance
| PHASES.md criterion | Evidence |
|---|---|
| Migration, restart, integrity and interrupted-task tests | Tables above |
| No duplicate execution records from repeated events | Database constraints and duplicate tests |
| Unknown usage remains unknown | Nullable columns and round-trip tests |
