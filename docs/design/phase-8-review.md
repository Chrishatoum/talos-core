# Independent Phase 8 review

Reviewed in a fresh agent on 2026-12-13 after implementation, with a second source
review after fixes. Scope: operations, the shared state gate, database/ledger changes,
tests, deployment template and runbook. The reviewer did not author implementation.

| Finding | Resolution | Evidence |
|---|---|---|
| P2: copying/serializing SQLite before enforcing the offline size budget could allocate excessive memory. | Check total source file sizes and SQLite page allocation before copying. | `test_large_state_refused_before_sqlite_copy`, `test_database_image_budget_is_checked_before_copy`. |
| P2: stock argument parser errors could echo private supplied values. | Both command entry points use a parser that emits fixed error text. | `test_invalid_arguments_do_not_echo_private_values`; shared parser used by rehearsal. |
| P2: failure syncing marker removal could release locks with inhibition absent. | Recreate inhibition best-effort before releasing locks and propagate the original failure. Persistent host masking remains required for storage failures. | `test_failed_completion_sync_restores_inhibition`. |

Re-review conclusion: all three findings resolved; no remaining blocking finding
identified within the approved offline scope. The additional SQLite-file preflight
refuses redirection before opening, and the WAL regression covers a committed change
left only in the log by an abrupt process exit.

This was a source and test-inspection review. The reviewer did not execute tests;
the implementation agent ran the suites recorded in [PROGRESS](../PROGRESS.md).
Neither review nor local tests establish Ubuntu deployment, OS isolation, Phase 6/7
activation/reconciliation, encrypted host storage, hardware power recovery or live use.

## Integration review on 2026-12-14

A fresh reviewer inspected the integration of Phases 6 and 7. The following
regressions reproduced the issues before the fixes in `debd22a`.

| Finding | Change | Regression |
|---|---|---|
| A live socket remained reachable after state was marked. | Check both client and server, including raw requests. | `test_live_socket_refuses_marked_state` covers both markers. |
| Repair could traverse a mounted tree or skip unreadable entries. | Enumerate explicitly, reject mounts and fail on traversal errors. | `test_repair_refuses_nested_mount` checks refusal before any permission change. |
| Shared Git settings can override private creation modes. | Refuse repositories configured with `core.sharedRepository`. | `test_git_refuses_shared_repository` |

The runbook now distinguishes completed offline integration from the outstanding
Ubuntu drill and any future approval to activate recovered state.
