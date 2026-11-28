# Progress
Record for each milestone: changes, test commands/results, known limitations, security review, user approval and next phase.

## History
- Privacy-first specification updated.
- Renamed project to TALOS and documented subsystem branding; no implementation changes.
- 2026-11-28: Phase 0 plan approved by the owner (decisions D-001 to D-013).

## Phase 0: Foundation
**Status: implemented on branch `phase-0`, awaiting owner review. Not merged, not pushed.**

### Changes
- uv project, lockfile, ruff, strict mypy, pytest.
- `config.py`, `models.py`, `errors.py`, `__main__.py` (`check-config`).
- `sentinel/`: registries, disclosure grants, pure policy, authorizer, storage root checks.
- `vault/gateway.py`: contained reads and authorized delivery.
- Fake recipients, synthetic fixtures, privacy tests, secret scan, network guard.
- Placeholder packages for later subsystems (docstrings only).
- THREAT_MODEL.md and DECISIONS.md added; README, ARCHITECTURE, SAFETY and PHASES updated.

### Test results (2026-11-28, macOS 26.5.2, fresh clone of `e2b5af1`, empty uv cache)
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
Self-review and the mutation check only. No independent review. Limitations are listed in
THREAT_MODEL.md.

### Deferred requirements
| Needed by | Requirement |
|---|---|
| Phase 1 | Provider contract (async) and how it plugs into the gateway's recipient; vendor identity rules; no live calls. |
| Before Phase 2 ends | OS isolation, separate users, filesystem and egress limits, handling of CLI credentials and ambient CLI config or connectors; demonstration on the target OS. |
| Phase 3 | Persist grants (including spent and revoked ids) and policy decisions; retention periods. |
| Phase 4 | Task state machine; how a goal's classification is declared, otherwise Telegram goals default to RESTRICTED and wait for a local processor. |
| Phase 5 | "Provider" versus "vendor" independence across artifact lineage; sandbox for running model-written tests. |
| Phase 6 | Review approval type; authenticated local interface for approvals (no phase currently builds one); reclassification workflow; showing the owner exact content and digest before a grant. |
| Phase 7 | Fixed status-only notification templates; reconcile "receives verified draft" with PUBLIC-only Telegram. |
| Phase 8 | Encryption method, backups, deeper root checks (ancestors, ACLs, file modes). |
| Open | Vault manifest file format; maximum lifetime for standing grants; CI. |

### Approval
Owner review: **pending**. Phase 1: not started.
