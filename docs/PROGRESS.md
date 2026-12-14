# Progress
Record for each milestone: changes, test commands/results, known limitations, security review, user approval and next phase.

## History
- Privacy-first specification updated.
- Renamed project to TALOS and documented subsystem branding; no implementation changes.
- 2026-11-28: Phase 0 plan approved by the owner (decisions D-001 to D-013).
- 2026-11-28: review of `f7f2a8c` returned "pass with conditions"; owner approved D-014.
- 2026-11-29: owner signed off Phase 0, authorized the merge into `main` and the start of Phase 1.
- 2026-11-30: owner approved Phase 1, authorized the merge into `main` and its push, and asked
  for a Phase 2 design to approve before any code.
- 2026-11-30, added after sign-off: the owner reported the completed follow-up review of
  Phase 1.
- 2026-11-30: owner approved the Phase 2 design with changes (D-018 to D-020) and asked for an
  implementation plan to review before any code.
- 2026-11-30: owner approved the Phase 2 plan with one change (D-022) and chose a build with a
  final reviewer.
- 2026-11-30: owner reviewed Phase 2 at `f10156f`: pass with conditions. The branch stays
  local.
- 2026-12-01: owner verified the fixes, signed off Phase 2 at `fe82cef`, authorized a local
  merge into `main` (no push) and asked for a Phase 3 design to review before any code.

## Phase 0: Foundation
**Status: signed off by the owner on 2026-11-29 and merged into `main`.**

### Changes
- uv project, lockfile, ruff, strict mypy, pytest.
- `config.py`, `models.py`, `errors.py`, `__main__.py` (`check-config`).
- `sentinel/`: registries, disclosure grants, pure policy, authorizer, storage root checks.
- `vault/gateway.py`: contained reads and authorized delivery.
- Fake recipients, synthetic fixtures, privacy tests, secret scan, network guard.
- Placeholder packages for later subsystems (docstrings only).
- THREAT_MODEL.md and DECISIONS.md added; README, ARCHITECTURE, SAFETY and PHASES updated.

### Review follow-up (2026-11-28)
The review was supplied by the owner; it covered `f7f2a8c` against `main`.

| Finding | Outcome |
|---|---|
| Medium 1: malformed registry shape raised a traceback | Fixed; config and CLI regression tests. |
| Medium 2: directories inside bare repositories accepted | Fixed for vault, state and config; regression tests. |
| Medium 3: one single-use grant covered repeated items | Fixed per D-014; policy and gateway tests. |
| Medium 4: filesystem guarantees overstated | Documented in THREAT_MODEL.md. Code changes deferred to before live data. |
| Low: two readings of digest binding | SAFETY.md clarified: digest required for single-use grants only. |
| Low: unknown config keys echoed | Fixed. Messages name the containing table, not the key. |
| Low: repeated hashing and sorting in grant matching | Fixed. |

Working tree on top of `f7f2a8c`, macOS, Python 3.12.13, existing environment, offline:
`pytest` 351 passed; `ruff check` no findings; `ruff format --check` 54 files formatted;
`mypy` no issues in 40 source files. Not rerun: fresh clone, Python 3.14, mutation check,
`check-config` by hand.

Follow-up review of these changes before commit (supplied by the owner): **pass for Phase 0**.
It reports 351 tests passed, ruff lint and format clean, mypy clean across 40 source files and
`git diff --check` clean, on macOS with Python 3.12.13 in the existing environment. Fresh
installation, Python 3.14 and Ubuntu were outside that rerun.

### Test results (2026-11-28, macOS 26.5.2, fresh clone of `32c832c`, empty uv cache)
| Command | Result |
|---|---|
| `uv sync --locked` | exit 0 |
| `uv run --locked pytest` (Python 3.12.13) | 321 passed |
| `uv run --locked ruff check .` | no findings |
| `uv run --locked ruff format --check .` | 54 files formatted |
| `uv run --locked mypy` | no issues in 40 source files |
| `pytest` on Python 3.14 | 321 passed |
| `check-config`: valid, loose vault permissions, invalid file | exit 0, 1, 1 with explanatory messages |
| 25 deliberate rule breakages, one at a time, scratch copy | all caught by tests |

The mutation check was a one-off script and is not part of the repository.

### Acceptance criteria (PHASES.md)
| Criterion | Result | Evidence |
|---|---|---|
| Fresh checkout can run tests | Met on macOS | Table above. Needs network for the first sync. |
| Invalid config produces understandable errors | Met | `tests/unit/test_config.py`, `test_cli.py` |
| No secrets tracked | No findings | Pattern scan of current files; not proof, history not scanned. |
| Restricted and unknown classifications denied for cloud | Met | `tests/privacy/test_policy.py`, `test_gateway.py` |
| Separate roots validated | Met as a load-time check | `tests/privacy/test_roots.py`; not process isolation. |

### Pre-live privacy gates (SAFETY.md)
| Gate | State |
|---|---|
| Unauthorized domain access denied | Tested |
| Unclassified data blocked from cloud | Tested |
| Local-only content cannot reach cloud | Tested at policy and gateway; no router exists |
| Reviewer needs separate authorization | Tested at policy and gateway; no reviewer exists |
| Altered content invalidates approval | Tested for disclosure grants |
| Logs omit sensitive payloads | Partly: errors, decisions, repr. No logging system yet |
| Telegram notifications omit sensitive payloads | Policy only; no notifications exist |
| No credentials in prompts, test output or Git | Partly: file scan only; no prompts exist |
| Revoked access fails closed | Tested |
| Isolation documented and demonstrated | Documented as absent. **Not demonstrated** |

### Defects found and fixed during implementation
- Opening a directory as a vault file or config file leaked a descriptor; for config it also
  raised an unhandled error.
- An unresolvable `~user` path raised an unhandled `RuntimeError`.

### Assumptions
- One owner, one process, macOS for development. Nothing has run on Ubuntu 24.04.
- Application code, dependencies and the system clock are trusted.

### Security review
Self-review and the mutation check for `f7f2a8c`, then the review and follow-up review above.
Limitations are listed in THREAT_MODEL.md.

### Deferred requirements
| Needed by | Requirement |
|---|---|
| Isolation gate (before any live use) | OS isolation, separate users, filesystem and egress restrictions, handling of CLI credentials and ambient CLI config or connectors; demonstration on the target host and owner approval. Moved out of Phase 2 on 2026-11-30 (D-018). |
| Phase 3 | Persist grants (including spent and revoked ids) and policy decisions; retention periods. |
| Phase 4 | Task state machine; how a goal's classification is declared, otherwise Telegram goals default to RESTRICTED and wait for a local processor. |
| Phase 5 | "Provider" versus "vendor" independence across artifact lineage; sandbox for running model-written tests. |
| Phase 6 | Review approval type; authenticated local interface for approvals (no phase currently builds one); reclassification workflow; showing the owner exact content and digest before a grant. |
| Phase 7 | Fixed status-only notification templates; reconcile "receives verified draft" with PUBLIC-only Telegram. |
| Isolation gate (privacy gates) | Bind config containment to the opened file; enforce or verify vault mount boundaries on the target host. |
| Phase 8 | Encryption method, backups, deeper root checks (ancestors, ACLs, file modes). |
| Open | Vault manifest file format; maximum lifetime for standing grants; CI. |

### Approval
Owner sign-off: **given 2026-11-29**, after the follow-up review reported the conditions resolved.
Known gaps carried forward: Ubuntu untested; the "Before live data" requirements above.

## Phase 1: Provider interface
**Status: signed off by the owner on 2026-11-30 and merged into `main`.**

### Changes
- `forge/`: provider contract, runtime validation, event recorder, dispatcher.
- `vault/gateway.py`: now a reader only; delivery and recipients removed.
- `DisclosureDeniedError` moved to Sentinel; `DispatchError` added.
- Fake providers, shared contract suite, source boundary checks; Phase 0 gateway tests moved
  to the dispatcher and reader.
- `docs/PROVIDERS.md`, design and plan under `docs/design/`.

### Test results (2026-11-29, macOS 26.5.2, fresh clone of `30ab0ce`, empty uv cache)
| Command | Result |
|---|---|
| `uv sync --locked` | exit 0 |
| `uv run --locked pytest` (Python 3.12.13) | 432 passed |
| `uv run --locked ruff check .` | no findings |
| `uv run --locked ruff format --check .` | 69 files formatted |
| `uv run --locked mypy` | no issues in 52 source files |
| `pytest` on Python 3.14 | 432 passed |

The commit after this clone changes documentation only.

### Acceptance criteria (PHASES.md)
| Criterion | Result | Evidence |
|---|---|---|
| Same contract suite passes for fakes | Met | `tests/contract/test_provider_contract.py`; one factory, six scenarios |
| No live provider calls | Met | No adapter or wired provider; `tests/privacy/test_boundaries.py`; no model requests during research |
| Unavailable provider does not crash the service | Met | Contract suite, `test_dispatch.py`, `test_dispatch_outcomes.py` |

### Security review
Self-review during the build found that a provider could lower draft and
vault labels through shared objects; fixed with a regression test (I-013). No mutation check
was run for this phase.

An outside review of `95fe605` gave **pass with conditions**; both findings are fixed:
| Finding | Fix | Regression tests |
|---|---|---|
| Medium: the deadline could expire during preparation and the provider still be called | The clock is read after all preparation, immediately before the call; the timer uses the time left then | Zero calls and a spent grant; timer covers only the remainder |
| Low: caller cancellation left the event recorder open | The recorder closes in `finally` | Late events ignored, with cancellation raised or swallowed |

It also asked for the Codex research to cover the ChatGPT plan integration (PROVIDERS.md).

After the fixes (2026-11-30, macOS, fresh clone of `026bedd`, empty uv cache): `uv sync
--locked` succeeds; 440 tests, ruff lint and format (69 files) and strict mypy (52 source
files) pass on Python 3.12.13; tests also pass on 3.14. The eight new tests failed before the
fix. The commit after this clone changes this file only. The table above is the earlier run.

Follow-up review: completed by the owner at `15b5187` **before sign-off**. The owner verified
440 passing tests and clean lint, formatting and strict mypy checks, and accepted I-012 to
I-016. This result was added to this record **after** sign-off (2026-11-30); the record merged
at sign-off did not yet include it.

### Known limitations and deferred issues
- In-process checks only; see THREAT_MODEL.md. Nothing has run on Ubuntu.
- Two short-deadline tests (10 ms and 50 ms) could fail on a very slow machine.
- The 32-item limit is defined in both the vault reader and the dispatcher.
- CLI research is partly from machine summaries; Antigravity CLI was not researched.

### Blockers for real adapters
Unattended subscription use is unresolved for Claude Code. Codex documents scripted use and
a plan integration for local personal projects, but the rules for TALOS's path are not
verified. Gemini CLI no longer serves consumer accounts (PROVIDERS.md). Owner decision needed. Phase 2
work with fake subprocesses is not blocked.

### Approval
Owner sign-off: **given 2026-11-30**, including implementation choices I-012 to I-016.
Known gaps carried forward: Ubuntu untested; the limitations and blockers above.
Phase 2: see below.

## Phase 2: Execution engine
**Status: signed off by the owner on 2026-12-01 and merged into the local `main`. Not
pushed.**
Design and plan: `docs/design/phase-2-execution-engine.md`, `docs/design/phase-2-plan.md`.
Fake programs only. Development is on macOS; Ubuntu is unverified.

### Changes
- `forge/`: command specification, launcher, supervisor, process probing and exit watching,
  run ledger, capacity limiter, executor, subprocess provider.
- Dispatcher: reserves capacity first; new `busy` status and `destination_held`.
- `python -m talos runs list` and `runs release`.
- Fake program, misbehaving supervisors, process boundary rules, documentation.

### Test results (2026-11-30, macOS 26.5.2, fresh clone of `77135a5`, empty uv cache)
| Command | Result |
|---|---|
| `uv sync --locked` | exit 0 |
| `uv run --locked pytest` (Python 3.12.13) | 732 passed |
| `uv run --locked ruff check .` | no findings |
| `uv run --locked ruff format --check .` | 100 files formatted |
| `uv run --locked mypy` | no issues in 81 source files |
| `pytest` on Python 3.14 | 732 passed |
| Process tests, 20 runs in a row (existing environment) | 184 passed each time; no leftover process |

The commit after this clone changes this file only. Before the final review, 15 deliberate
breakages of cleanup and capacity rules were each caught by a test; this was not repeated
after the review fixes.

### Acceptance criteria (PHASES.md)
| Criterion | Result | Evidence |
|---|---|---|
| Parallel execution and bounded concurrency | Met on macOS | `test_parallel_runs`, `test_capacity.py`, `test_dispatch_capacity.py` |
| Failure, cancellation, timeout and cleanup | Met on macOS | Supervisor, executor, cancellation, loss and contract tests |
| No leaked capacity or orphaned processes in tests | Met on macOS, for fake workers that stay in their group | Capacity assertions; leftover check on every test that starts the fake program |

### Security review
One fresh review of `a960b45..1398ad8`: startup cancellation, supervisor loss and restart
holds held on every path it traced; verdict "with fixes". Fixed, test first:
| Finding | Fix |
|---|---|
| A directory made unwritable by a program held its destination for good, and each refused release was logged as a release | Owner access is restored before removal, links never followed; a release is logged only after the files are gone |
| The executor accepted a limiter that ignored leftover records | Refused at construction |

### Owner review (2026-11-30, `f10156f`): pass with conditions
The owner verified 732 passing tests, clean ruff lint and format, strict mypy (81 source
files) and a clean branch diff check, on macOS with Python 3.12.13 in the existing
environment. Fresh installation, Python 3.14 and the breakage checks were not repeated.

| Finding | Fix | Regression tests |
|---|---|---|
| Medium: a pipe setup error after the supervisor started was reported as never started, freeing capacity | Everything that can fail happens before the supervisor starts; a later close error is ignored and the run is followed | A fault at each of the five pipe setups: no process, no leaked descriptor. A fault after the start: normal evidence-based run |
| Medium: a provider wired under another id than its command's could hold the wrong destination | The dispatcher requires both ids to match at construction | Mismatched and missing id |
| Low: the log recorded a release before it completed | `cleanup_verified` before record removal, `released` after it | Record removal fails; either log write fails |

After the fixes (2026-11-30, macOS, working tree on top of `f10156f`, existing environment):
744 tests, ruff lint and format (102 files) and strict mypy (82 source files) pass on Python
3.12.13; the 744 tests also pass on 3.14. Twelve new tests and two extended ones failed
before the fixes. 138 process tests passed in each of 20 runs, with no leftover process. Not
run: fresh clone, breakage check.

Blocker for automatic retry logic: the slow start reported as `unavailable` (below).

Owner verification of `fe82cef` (2026-12-01), macOS, Python 3.12.13: 744 tests, ruff lint
and format, strict mypy and `git diff --check` pass; all three fixes verified.

### Deferred issues
- `Start` is still sent after saving the supervisor id fails; the program never runs.
- A stop signal landing as a supervisor wait returns can report a finished program as
  `provider_error`.
- A start slower than the confirm timeout is reported `unavailable` although the program may
  have run and read input. **Blocks automatic retry logic; fix before any retry or
  disclosure logic relies on it.**
- `runs list` removes leftover temporary record files.
- The loop-shutdown test accepts both held and released outcomes.
- Record syncs run on the event loop.
- Linux path unverified; short deadlines in some tests could fail on a very slow machine.

### Limitations
See THREAT_MODEL.md. Programs are not confined; a process that leaves its group can escape.

### Approval
Owner sign-off: **given 2026-12-01** at `fe82cef`, including implementation choices I-017
to I-022.
Known gaps carried forward: Ubuntu untested (including the owner's Dell); the deferred
issues and limitations above. Live providers and personal data stay behind the isolation
gate; the ambiguous slow start still blocks automatic retries.

## Phase 3: Durable persistence
**Status: signed off by the owner on 2026-12-08 at `831f8bf` and merged into the local
`main`. Not pushed.**
Design and plan: `docs/design/phase-3-durable-memory.md`, `docs/design/phase-3-plan.md`
(approved 2026-12-01 and 2026-12-04, with two clarifications). Synthetic data and fake
workers only. Development is on macOS; Ubuntu is unverified.

### Changes
- `memory/`: database and migrations, content files, records, durable grants, attempt journal,
  recovery, retention. `forge/journal.py` interface; the dispatcher records every attempt.
- Commands: `state check|list|purge`, `grants revoke-all`.
- The disclosure decision, grant spending and attempt commit in one transaction before the
  provider is called; the dispatcher refuses grants and a journal on different databases.
- Restart marks unfinished attempts interrupted and never runs anything again.

### Test results (2026-12-04, macOS, fresh clone of `301ddf9`, empty uv cache)
| Command | Result |
|---|---|
| `uv sync --locked` | exit 0 |
| `uv run --locked pytest` (Python 3.12) | 912 passed |
| `uv run --locked ruff check .` / `ruff format --check .` | clean / 124 files formatted |
| `uv run --locked mypy` | no issues in 103 source files |
| `pytest` on Python 3.14 | 912 passed |
| Restart tests, 20 runs in a row | 11 passed each time |

After the final review fixes (see below) the suite is 918 tests on the working tree
(ruff, format and mypy clean); the fresh-clone run was not repeated after those fixes.
Ten deliberate breakages (commit before call, grant spending, reused ids, reconciliation,
interrupt on cancel, outcome comparison, digest check on read, refusal to recreate, shared
content retention, `SECRET` refusal) were each caught by a test.

### Acceptance criteria (PHASES.md)
| Criterion | Result | Evidence |
|---|---|---|
| Migration, restart, integrity and interrupted-task tests | Met | `test_database.py`, `test_restart.py` (crash at five points in a real subprocess), `test_journal.py` |
| No duplicate execution records from repeated events | Met | Unique constraints; duplicate and conflicting-outcome tests |
| Unknown usage remains unknown | Met | Nullable columns; `test_unknown_usage_stays_null` |

### Final review (one fresh reviewer, whole branch)
No critical findings. **Important, fixed:** a deleted, emptied or table-less database was
replaced by a new empty one when no content files remained, which lost spent-grant ids
(fix: marker file, I-031; tests `test_deleted_database_is_refused_even_with_no_other_files`,
`test_emptied_database_is_refused`). **Minor, fixed:** the deadline read and draft wrapping now
sit inside the interrupt path; a raw `OSError` at open is translated.
**Minor, deferred:** `F_FULLFSYNC` is now used for directories and the Phase 2 run ledger and
could fail on volumes that refuse it (consider falling back to `fsync`); `state check` does
not parse stored grant rows or times; interrupted tasks keep their goal's text on disk until
Phase 4 can resolve them.
Reviewer left to later: dispatch content is not bound to the task's stored text (Phase 4);
calling the authorizer directly with the durable store spends grants without an attempt
record.

### Owner review (2026-12-08, `88faa3e`): pass with conditions
Owner verified 918 tests, lint, format, strict mypy and the diff check. Accepted I-023,
I-025 to I-027 and I-029 to I-031. I-024 and I-028 were conditional on findings 1 and 2.
All three findings were fixed test-first, and each new test was seen to fail first:
1. **Medium, fixed:** a caller could dispatch inside an open transaction. `begin` then joined
   it, the provider could run, and an outer rollback would undo the attempt record and the
   grant spend. `begin` and `finish` now require an outermost transaction
   (`Database.transaction(outermost=True)`) and refuse to join (I-032). Tests:
   `test_dispatch_inside_an_open_transaction_is_refused` (no provider call, grant unspent,
   task pending) and `test_begin_and_finish_refuse_to_join_an_open_transaction`. With the
   fix removed, the dispatcher test fails.
2. **Low, fixed:** `state check` could change the journal mode. It now opens read-only and
   leaves the journal mode alone. A cleanly closed database is read as immutable, so no
   sidecar files are created. After an unclean stop the existing log is read too (I-033).
   Tests: `test_check_mode_leaves_a_rollback_journal_database_unchanged` (bytes and mode
   unchanged), `test_check_mode_cannot_write` and `test_check_mode_reads_an_unclean_log`.
3. **Low, fixed:** an outcome replay with identical draft bytes but a different label was
   accepted. The comparison now includes classification, domains and categories. Test:
   `test_same_bytes_with_a_different_label_is_a_conflict`.

### Test results after the owner review fixes (2026-12-08, macOS, fresh clone of `831f8bf`, empty uv cache)
| Command | Result |
|---|---|
| `uv sync --locked` | exit 0 |
| `uv run --locked pytest` (Python 3.12) | 924 passed |
| `uv run --locked ruff check .` / `ruff format --check .` | clean / 124 files formatted |
| `uv run --locked mypy` | no issues in 103 source files |
| `git diff --check c54d6fb..HEAD` | clean |
| `pytest` on Python 3.14 | 924 passed |
| Restart tests, 20 runs in a row | 11 passed each time |

The commit after this clone changes this file only.

### Rulings and choices awaiting review
I-024, I-028, I-032 and I-033 in DECISIONS.md.

### Limitations
See THREAT_MODEL.md. SQLite is a source of permission: anything running as your user can
edit it, so nothing live may run before the isolation gate shows workers cannot reach the
state root.

### Approval
Owner sign-off: **given 2026-12-08** at `831f8bf` (branch head `7a80511` adds only test
results), including implementation choices I-023 to I-033. The owner reran 924 tests on
macOS with Python 3.12.13, plus lint, format, strict mypy and the diff check.
Known gaps carried forward: Ubuntu untested (including the owner's Dell); the deferred minors
above (`F_FULLFSYNC` on volumes that refuse it, `state check` not parsing stored values,
interrupted tasks kept until Phase 4). Live providers and personal data stay behind the
isolation gate; the ambiguous slow start still blocks automatic retries.

## Phase 4: Planning, scheduler and router
**Status: signed off by the owner on 2026-12-10 at `9794200` and merged into the local
`main`. Not pushed.**
Design and plan: `docs/design/phase-4-scheduler.md` (D-030 to D-038),
`docs/design/phase-4-plan.md`. Trusted plans and fake workers only; no command starts the
scheduler. Development is on macOS; Ubuntu is unverified. The dashboard preview
(`docs/design/dashboard-preview.md`) is approved as a separate follow-up and not built.

### Changes
- Migration 0002 (tasks rebuilt with foreign keys off, checked before commit): `abandoned`,
  waiting reasons with the destination waited for, `ready_since`, cancellation requests,
  `task_inputs`, `route_decisions`, `destination_states`, `task_events`.
- `atlas/plan.py`: trusted plans and validation. `memory/plans.py`: stored in one transaction.
- `memory/scheduling.py`: facts, waits, routes, pauses, cancellation with propagation, retry,
  abandon. `nexus/`: readiness, effective-label routing, requests from stored content, the
  scheduler, task status (including "Cancelled · destination held").
- Commands: `task retry|abandon|cancel`, `goal cancel|show`, `destination clear`.

### Test results (2026-12-09, macOS, fresh clone of `908794c`, empty uv cache)
| Command | Result |
|---|---|
| `uv sync --locked` | exit 0 |
| `uv run --locked pytest` (Python 3.12) | 1042 passed |
| `uv run --locked ruff check .` / `ruff format --check .` | clean / 148 files formatted |
| `uv run --locked mypy` | no issues in 124 source files |
| `git diff --check 6d9490c..HEAD` | clean |
| `pytest` on Python 3.14 | 1042 passed |
| Restart tests (Phase 3 and scheduler), 20 runs | 16 passed each time |
| Scheduler and cancellation tests, 20 runs | 32 passed each time |

The commit after this clone changes this file only. Twelve deliberate breakages were each
caught by a test: launching twice, effective-label routing, approval versus policy waits, no
reroute when busy, aging, cancellation settling, the destination-held status, errors reported
instead of skipped, the completion race, propagation sparing ended tasks, the migration's
foreign-key check, and damaged content.

### Acceptance criteria (PHASES.md)
| Criterion | Result | Evidence |
|---|---|---|
| Parallel independent branches, dependency ordering | Met | `test_parallel_branches_overlap`, `test_chain_runs_in_dependency_order`, diamond test |
| Cycle rejection | Met | `test_invalid_plan_is_refused` |
| Cancellation propagation | Met | `test_cancellation.py`, `test_scheduling_records.py` |
| Unavailable-provider pause | Met | cooldown, rate-limit and auth-error tests |
| Fair scheduling | Met | `test_older_low_priority_task_wins_a_slot_under_sustained_load` |
| Classification and destination before dispatch; no local-only cloud fallback | Met | plan label checks, router floors, Sentinel at dispatch |

### Final review (one fresh reviewer, whole branch)
Privacy routing, the migration and history preservation held. Fixed, each with a test that
failed first:
- **Critical:** errors while recording a cooldown or denial after a dispatch were lost; they
  now stop the scheduler and are raised.
- **Important:** cancelling a task right after launch faulted the scheduler; launched but
  unstarted attempts are now stopped too.
- **Important:** a done-callback race could lose a running attempt and drive the launch count
  negative, causing busy round trips; attempts are tracked by their asyncio task and cleaned
  up in one place after they finish.
- **Re-graded to Important:** a failure while settling a cancelled task was suppressed; it is
  now a fault.

**Deferred minors:** a second fault during cancel-all is dropped; `stop()` before `run()`
starts is lost; `destination clear` removes any pause, not only an owner pause (each
clearance is now recorded); route rows are written for
`input_too_large` and `content_damaged`; each cycle re-hashes every pending task's content.

### Owner review (2026-12-10, `908794c`): pass with conditions
The owner accepted I-034 to I-040 and asked for I-041 to keep a clearance record. Three
findings, each fixed with a test that failed first:
1. **Medium:** cancelling the coroutine running `run()` or `run_until_idle()` could leave
   workers running. The whole loop now cancels and awaits in-flight attempts on any exit
   (I-043). `test_cancelling_the_scheduler_stops_its_workers` checks inside the event loop,
   before asyncio's own shutdown, that the worker stopped and the attempt is interrupted.
2. **Medium:** a later result could shorten a cooldown or replace an owner pause. Owner
   pauses are now kept and overlapping cooldowns keep the later end (I-042), tested in both
   orders at the store and with two attempts at one destination.
3. **Medium:** malformed plan text passed validation. Empty instructions and non-UTF-8 text
   are refused before anything is stored (I-044); a refused plan leaves no rows or files.
I-041 revised: migration 0003 adds `destination_clearances`.

### Test results after the owner review fixes (2026-12-10, macOS, fresh clone of `9794200`, empty uv cache)
| Command | Result |
|---|---|
| `uv sync --locked` | exit 0 |
| `uv run --locked pytest` (Python 3.12) | 1058 passed |
| `uv run --locked ruff check .` / `ruff format --check .` | clean / 149 files formatted |
| `uv run --locked mypy` | no issues in 125 source files |
| `git diff --check 6d9490c..HEAD` | clean |
| `pytest` on Python 3.14 | 1058 passed |
| Restart tests, 20 runs | 16 passed each time |
| Scheduler, cancellation and pause tests, 20 runs | 42 passed each time |

The commit after this clone changes this file only. Removing each of the five new fixes
(loop cleanup, owner pause kept, later cooldown kept, plan text checks, clearance record)
made its tests fail.

### Rulings and choices awaiting review
I-041 (revised) to I-044 in DECISIONS.md. `goal show` reconciles on open like the other state
commands.

### Limitations
See THREAT_MODEL.md, Phase 4 entries.

### Approval
Owner sign-off: **given 2026-12-10** at `9794200` (branch head `a0e513d` adds only test
results), including implementation choices I-034 to I-044 (I-041 as revised). The owner reran
1058 tests on macOS with Python 3.12.13, plus lint, format, strict mypy and the diff check.
Known gaps carried forward: Ubuntu untested; the deferred minors above; vault inputs
deferred; no command starts the scheduler. Live providers and personal data stay behind the
isolation gate. Next: the offline dashboard preview (separate follow-up).

## Follow-up: offline dashboard preview
**Status: reviewed by the owner in Chrome on 2026-12-10 and merged into the local `main`. Not
pushed.** Owner fix before merge: a pending task the scheduler has not evaluated yet reads
`Pending: not evaluated yet`, or the reason stored state already shows (for example
`Pending: dependencies`), never `Pending: ready`; the same applies to `goal show`.
Proposal: `docs/design/dashboard-preview.md` (approach A, approved 2026-12-08).
`tests/tools/dashboard_preview.py` and `preview_template.html` replay five synthetic scenarios
into one self-contained HTML file: task graph with dependency and input links, the worker
chosen and the routing reason, waiting reasons, worker slots, holds and pauses, and a
timeline of wake-ups, launches and attempt ends. `tests/unit/test_dashboard_preview.py`
checks that each scenario shows what it promises, that the opening frame says why nothing
has started, that the page holds no synthetic task text
or drafts, and that it references nothing external. 1063 tests pass on macOS; ruff, format and
mypy clean. Not part of the application: nothing under `src/talos` imports it. It reads one
private capacity counter for the worker slots, which is acceptable in a test tool.

## Phase 5: Independent review
**Status: signed off by the owner on 2026-12-13 at `57567d0` and fast-forward merged into the
local `main`. Not pushed.** Fake workers only. Design and plan approved 2026-12-12
(D-039 to D-043, D-045 to D-050): `docs/design/phase-5-review.md`,
`docs/design/phase-5-plan.md`.

A reviewer whose corrections fed a revision counts as a contributor (owner decision, no automatic
exception): with two vendors, a second-round draft waits for a third vendor or the owner.

### Changes
- Migration 0004: review columns on tasks (kind, level, consequential, checks, criteria count,
  revision round 0 to 2, acceptance, `dependency_unverified`), `goals.review_default`,
  `executions.vendor`, `attempt_sources`, `verifications`, `review_replies`, `revisions`
  (one per verdict, at most two automatic rounds, enforced by the database).
- `council/`: review levels, criterion ids `c1..cN`, structure checks, the strict verdict
  parser and the decision table. It imports nothing outside models and errors.
- Lineage (D-045): every attempt records its vendor and sources; contributors are computed
  recursively through inputs and earlier versions, plus the corrections reviewer.
  Unknown lineage excludes every reviewer.
- `memory/verification.py`: drafts to verify, review tasks, replies, verdicts and revisions;
  every recorded result and its state change commit together (D-049).
- `nexus/review.py`: the review step at the start of each scheduler cycle. Review tasks are
  routed away from every contributor; dependents wait as `dependency_unverified` until the
  draft is accepted; review attempts record the reviewed draft and every input sent (D-050).
- Statuses: "Draft ready · not reviewed", "Checks passed · not reviewed", "Under review",
  "Awaiting reviewer", "Revising (round n of 2)", "Verified", "Verified · awaiting your
  approval", and "Review failed / inconclusive / incomplete: your decision". `task retry`
  gives an owner revision or reruns an unusable review without spending a round.
- Dashboard preview: a sixth scenario, "Independent review" (pass, fail with one revision,
  no eligible reviewer), statuses only.
- Plans: tasks that are checked or reviewed take at most 28 inputs.

### Final review (one fresh reviewer, whole branch)
Verdict "with fixes". Independence, strict verdicts, binding to the exact version, atomic
results and reviewer-text privacy held. Fixed, each with a test that failed first:
- **Critical:** after the owner cancelled a writer or its goal, a finished draft could still be
  sent to a reviewer or revised (spending a round), and the revision erased the cancel
  request. Now nothing automatic starts for a cancelled writer (I-057).
- **Important:** some "your decision" states had no working command; `task abandon` now ends
  them (I-058), and plans cap checked or reviewed budgets at 8 so revisions are never
  silently disabled (I-059).
- **Important:** a writer read "Under review" while its review waited for the owner; it now
  names the reason (I-060).

**Deferred minors (to Phase 6, owner decision 2026-12-13):** the no-reply settle path skips
the version check (unreachable today); the heading check matches by prefix, including inside
code blocks; status wording for an owner revision at round 0 and for a checks-only failure; a
damaged-draft writer can be abandoned but not re-checked.

### Owner review (2026-12-13, `8620d9a`): merge held for two fixes
The owner approved the eight-attempt cap (I-059), explicit owner retry after a cancel (I-057)
and the blocked-review status (I-060), and asked for two fixes, each now with a regression
test that failed first:
1. **Revision ordering** is by the revised draft's attempt number, which only grows; a clock
   adjustment can no longer select an older draft or corrections (I-061,
   `test_latest_revision_is_chosen_by_attempt_not_by_clock`).
2. **A malformed check specification** ends only its own task as `review_incomplete`; the
   scheduler continues (I-062, `test_malformed_check_spec_stops_only_its_own_task`).

### Test results (2026-12-12, macOS, fresh clone of `a9ff4e7`, empty uv cache)
| Command | Result |
|---|---|
| `uv sync --locked` | exit 0 |
| `uv run --locked pytest` (Python 3.12.13) | 1280 passed |
| `uv run --locked ruff check .` / `ruff format --check .` | clean / 175 files formatted |
| `uv run --locked mypy` | no issues in 149 source files |
| `git diff --check c6a6cbf..HEAD` | clean |
| `pytest` on Python 3.14.10 | 1280 passed |
| Restart (Phase 3, scheduler, review) and review cancellation tests, 20 runs | 46 passed each time |

The commit after this clone changes this file only. Deliberate breakages, each caught by a
test: lineage recursion removed (6 tests failed), the duplicate-key hook (1), the
`revision_round` CHECK (1), the `revisions.round` CHECK (1), the revision primary key (1),
the dependent gate (2), the verdict and its revision split into two transactions (the
restart test saw a stranded failure), a missing reply starting a revision, an owner retry
spending a round, reviewer corrections written to a log, and corrections obeyed as an
instruction. The four final-review fixes each had tests that failed before the fix.

### Test results after the owner review fixes (2026-12-13, macOS, fresh clone of `6ae5d81`, empty uv cache)
| Command | Result |
|---|---|
| `uv sync --locked` | exit 0 |
| `uv run --locked pytest` (Python 3.12.13) | 1282 passed |
| `uv run --locked ruff check .` / `ruff format --check .` | clean / 176 files formatted |
| `uv run --locked mypy` | no issues in 150 source files |
| `git diff --check c6a6cbf..HEAD` | clean |
| `pytest` on Python 3.14.10 | 1282 passed |
| Restart, review cancellation and reliability tests, 20 runs | 48 passed each time |

The commit after this clone changes this file only. Reverting each of the two fixes (ordering
by timestamp; not catching the decoding failure) made its regression test fail.

### Rulings and choices
I-045 to I-062 in DECISIONS.md, accepted with sign-off.

### Approval
Owner sign-off: **given 2026-12-13** at `57567d0`, after the owner verified both fixes and
reran their regression tests. Authorized: a fast-forward merge of `phase-5` into the local
`main`; no push. The four deferred minors move to Phase 6. Known gaps carried forward:
Ubuntu untested (does not block the local merge); `independent_and_owner` waits for Phase 6;
code tests wait for the isolation gate. Live providers and personal data stay behind the
isolation gate.

### Deferred issues
The minors above; Ubuntu untested; `independent_and_owner` cannot finish before Phase 6
(dependents wait); code tests wait for the isolation gate (D-042).

## Phase 6: Owner approval and the draft workspace
**Status: signed off by the owner on 2026-12-13 (commit implementation
`b39cfa4`); merged into local `main` with Phase 7 on 2026-12-14. No live-provider
enablement.**
`docs/design/phase-6-gate.md`, `docs/design/phase-6-plan.md`.
Tasks 1–9 provide durable review/disclosure requests, owner-authored versions, terminal-safe
draft display, private Git checkpoints and exact disclosure grants. Tasks 10–11 add owner
waiting protection, pending workspace cleanup, explicit workspace deletion and gate boundaries.
The full Phase 6 gate passed at implementation time; live providers and personal data remain
disabled.

### Independent-review finishing pass
The independent review found and the implementation now addresses:
- explicit workspace deletion records its pending cleanup before removal;
- approval expiry is rechecked inside the deciding transaction;
- approval and owner-import commits have repeated crash-point tests around both sides of the
  commit.

## Phase 7: Telegram PoC
**Status: signed off by the owner on 2026-12-14 at `6028f2a` and merged into local `main`
(fast-forward, not pushed). The owner's independent Codex run passed 151 Telegram,
notification, control-socket and service tests. Implementation choices I-063 to I-075 and the
deferred minor findings are accepted; Ubuntu verification moves to Phase 8. Simulated workers
and the simulated Telegram transport only. `python-telegram-bot==22.8` is locked for the Bot
API transport, which needs `transport = "bot-api"` and `serve --live-telegram`; it has not
been run against Telegram. No bot token, live polling, real provider or personal data is
enabled. Not merged: `dual-messaging` (inspected only) and `quota-routing` (its commit
`d732f44` was already in this branch's history before Phase 6 sign-off; nothing new merged).**

Revised design and 12-task plan approved on 2026-12-13 (D-059 to D-066, refinements R1 to R5).
Telegram is the primary interface; WhatsApp is on hold.

### What exists
- `talos serve`: scheduler, Telegram poller, outbox sender and notifier in one process, three
  simulated destinations from three simulated vendors, health in `<state>/runtime/`, bounded
  graceful shutdown, `talos health`.
- All 12 commands: `/start /help /task /status /tasks /workers /limits /approvals /cancel
  /pause /resume /history`. `/limits` shows "unknown" without a real report.
- Each update, its effect, its structured reply and the offset commit in one transaction;
  strangers and group chats are ignored with only the update id stored.
- Telegram approves a draft only through an open, unexpired request whose local presentation
  completed; disclosures and overrides stay local.
- `talos telegram setup`: hidden token prompt, 0600 file in the private config root.
- Private control socket: owner commands reach the running service.
- Messaging retention (7 days); grouped, throttled notifications without content.
- Phase 8 contract: `docs/design/phase-7-deployment-contract.md`.

### Independent review (one fresh reviewer, Phase 7 commits `b39cfa4..21ef3fe`)
Security core found sound (owner identity, Telegram approval rules, classification, atomic
processing, control socket, token handling, no content in messaging tables). Fixed test-first
in `75067e1`: shutdown blocked by the outbox's rate-limit sleeps; a stale offset after a quiet
week; urgent notices held back by the hourly cap and a starved summary; 10-second progress
interval; notifications to a chat that is not an allowed user's private chat (I-072 to I-075).

### Test results (2026-12-14, macOS, fresh clone of `9ae656d`, empty uv cache)
| Check | Result |
|---|---|
| Full suite, Python 3.12.13 and 3.14.10 | 1708 passed on each |
| ruff, format, strict mypy, `git diff --check` against `main` | clean |
| Restart, crash, end-to-end, control-socket and serve tests, 20 runs | 48 passed each time |
| Combined Telegram suite (155 tests, 14 files), forward, reversed and 5 shuffled orders, at `75067e1` | 155 passed each time |
| Breakage checks: receipt before effect, disclosure callback, unconfirmed presentation, health file in `runs/`, reply text in the outbox, no length cap, stranger id stored | each fails a named test |

A flaky test was found by the repeated runs and fixed in `5b7eeef`: the stranger-id check
matched the digits `999` inside an unrelated timestamp (about 1 run in 20). It now compares
stored values exactly. The owner's Codex run reported `test_duplicate_repeats_no_effect`
failing in the combined suite; it passes in every order at `75067e1` and later. A temporary,
never committed working-tree change failed that test with the same assertion.

### Deferred issues (minor)
- A storage error other than a conflict while processing one update stops the service and
  repeats on restart; nothing logs which component stopped.
- Control-socket commands run on the service's event loop: a large diff pauses polling, and a
  large non-ASCII draft can exceed the 4 MiB answer limit while TALOS runs.
- The notifier recomputes state for every unannounced final task each tick; cost grows with
  history.
- With the "health file in `runs/`" breakage, one test in the Telegram suite hangs instead of
  failing (the named tests fail).
- `talos draft show X > file` counts as presented once written and flushed.
- `PTB_TIMEDELTA` is set process-wide; revisit when real provider subprocesses exist.
- Ubuntu untested.

## Phase 8 — Independent offline delivery (2026-12-13)

**Status: implemented, tested and independently reviewed; awaiting owner milestone
sign-off. Phase 6/7 integration and Ubuntu acceptance are not complete.** Work stayed
in the `talos-core-phase-8` worktree on `phase-8`, based on `7f8ba5b`. No merge, push,
worktree removal, deployment, provider activation or real data was performed.

### Delivered

- Shared fail-closed inhibition/quarantine checks at both durable state openers,
  before and after their existing lock acquisitions.
- Offline maintenance uses the database then run-ledger locks, holds both through
  capture/publication/source revalidation, and preserves inhibition on failure.
  Completion-sync failure recreates the marker best-effort. Host mask/stop/cgroup
  verification remains an explicit prerequisite, not an application-side claim.
- Bounded AES-256-GCM-SIV authenticated snapshots with a separate 32-byte recovery
  key. The entire manifest and payload are authenticated, not just checksummed.
  Current memory/runs/work files, raw SQLite sidecars, held-run evidence and owner
  edits are retained, plus a logical SQLite image for in-memory verification.
- Wrong keys, tampering, malformed entries, traversal, links, special files,
  ownership/permission problems, changing trees, excessive size, missing state,
  incompatible schema/release and damaged referenced content fail closed.
- No-overwrite ciphertext publication and sealed quarantine restore. No extraction
  or activation command exists; old grants/tasks/approvals cannot become active through
  restore. Raw database copies outside this route remain unsafe.
- Local state-check/key-generation/backup/quarantine CLI with fixed error output;
  foreground signal/lock rehearsal and a network-disabled systemd template.
- [Runbook](DEPLOYMENT.md), [implementation contract](design/phase-8-plan.md),
  [independent review](design/phase-8-review.md), and decisions P8-01 through P8-06.
  Updated old getting-started restore advice so grant revocation alone is not presented
  as a safe recovery procedure.

### Validation

Environment: macOS, CPython 3.12.13; `cryptography` locked at 51.0.1. Git and `uv`
needed approved execution outside the editor sandbox. Initial worktree was clean on
`phase-8`; baseline was 1,282 passing tests. All fixtures and keys were synthetic.

| Final check | Actual result |
|---|---|
| `uv run --locked pytest` | **1,332 passed**, 92.69 seconds |
| `uv run --locked ruff check .` | All checks passed |
| `uv run --locked ruff format --check .` | 194 files already formatted |
| `uv run --locked mypy` | No issues in 164 source files; strict mode |
| Focused Phase 8 regression suite | 50 passed |

New tests cover real lock contention and the precheck/acquisition race; persistent
inhibition after abrupt process death; SIGTERM/SIGKILL of the synthetic harness;
committed WAL-only data after an unclean exit; sealed restore containing usable grants,
pending work and held records; authentication and malformed snapshots; existing-target
preservation; unsafe/changing trees; allocation bounds; fixed parser errors; and injected
publication/completion-sync failures. No systemd or Ubuntu test was run.

### Independent review

A fresh reviewer found three P2 findings: allocation before the size check, argument
parser echo, and lost inhibition on completion-sync failure. All were fixed with
regressions. Source re-review confirmed all three resolved and **no remaining blocking
finding within the approved offline scope**. The reviewer inspected source/tests and
did not execute tests; the implementation agent ran the results above.

### Outstanding and integration requirements

- **Phase 6:** final workspace/Git/deletion/pending-cleanup inventory, approval schema
  and retention exemptions. Unknown state roots currently fail closed.
- **Phase 7:** actual service lifecycle, one lock owner, readiness/heartbeat/interface
  health, safe credentials, shutdown, deduplication and fresh update boundary.
- **Restore activation:** deliberately unavailable. Owner reconciliation of later
  deletions/decisions/holds, revoked grants, superseded requests, nondispatchable old
  work and new authorization must be designed/tested before any activation.
- **Ubuntu/host:** encryption/swap/mount identity, independent backup media/key custody,
  systemd restrictions/restart/cgroup cleanup, private administration, core-dump policy,
  power/reboot behavior and measured disaster recovery remain unverified.
- **Limits:** 32 MiB decoded state including the logical database image, 10,000 entries,
  64 MiB JSON; larger state needs a reviewed streaming design. Authentication does not
  prove freshness. Same-uid hostile processes are outside the existing threat model.
  Persistent host masking is essential if storage cannot persist inhibition.
- No scheduled backup/purge, automatic upgrade/rollback or active restore exists.
  Seven daily/four weekly backups and 24-hour RPO/two-hour recovery remain proposals,
  dependent on eventual state size, hardware and storage. Existing retention is unchanged.

The independent offline deliverable is ready for owner review. Integration remains
blocked on explicit owner approval; this entry does not claim full Phase 8 host acceptance.

## Isolation gate (required before any live use)
**Status: not started.** Defined in PHASES.md. Real provider calls, including smoke tests, and
personal data stay disabled until OS isolation, filesystem and egress restrictions,
credential handling and the privacy gates are demonstrated on the target host and the owner
approves.

## 2026-12-13 — Optional quota routing with fake workers

- Added deterministic session and weekly headroom, reserves, per-role estimates,
  reset and freshness checks, and free-slot selection to Nexus. See ARCHITECTURE.md.
- Full suite passed 1,346 tests. After adding delayed-report protection the focused
  quota, scheduler and router suite passed 50 tests, including 13 quota cases.
  Ruff, formatting and strict mypy passed for the changed Python files.
- Trusted Python wiring only. No live usage source or shared-account accounting.

## 2026-12-14 — Phone review prototype

Separate phone-review branch from Phase 7. Telegram navigation, loopback browser
inbox with an ephemeral access key, grant duration selection, explicit read
confirmation and synthetic Mac demo. The existing local decision rules remain.
Full suite passed 1,713 tests. Ruff, formatting and strict mypy passed. A separate
375px headless Chrome drill on the final page completed simulated disclosure,
independent review and draft acceptance. Physical phones, remote tunneling and
live Telegram were not tested. Independent review required before deployment.

## 2026-12-14 — Phase 8 offline integration with Phases 6 and 7

Merged main at `8c1e4f7` into phase-8. Backups preserve private draft workspaces,
unimported edits and Git history, excluding runtime files. Older shared permissions
require explicit repair. Restores remain sealed. See the [review](design/phase-8-review.md)
for the live socket, mount traversal and shared Git settings fixes.

Two fresh local clones of `debd22a` on macOS, each with an empty uv cache,
passed `uv sync --frozen`, Ruff, format checks, strict mypy and the full suite.
Python 3.12.13 and 3.14.10 each passed 1,781 tests. The focused suite passed 46.

In a disposable copy, targeted tests caught all nine deliberate changes to Git umask,
shared repository refusal, hard links, mount checks, server and client marker checks,
workspace inclusion, runtime exclusion and backup preflight. The hard-link mutation
initially appeared to pass and was confirmed with a separate bytecode cache.
Additional simulated checks rejected an unreadable directory and nested, empty or
malformed Linux mount inventories. No Ubuntu or systemd validation was performed.

Synthetic data only. No live Telegram or provider contact, deployment or recovery
activation. Awaiting owner approval to merge into main. No push.
