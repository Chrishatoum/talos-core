# Threat model (Phases 0 to 4)

## Assets
Vault documents; credentials; runtime state; policy and configuration; the integrity of
approvals.

## Trust boundaries
| Party | Trust |
|---|---|
| Owner | Trusted. Sole source of authorization. |
| TALOS control plane (this code) and its dependencies | Trusted. Wires destinations, labels content, issues clocks. |
| Provider CLIs and models | Untrusted. No real adapter exists; fakes only. |
| Programs started by the execution engine | **Not confined.** Only a cooperative fake program is run. |
| Provider adapter code inside the process | Its replies, failures and events are checked; the code itself is not confined. |
| Documents, model output, messages, tool results | Untrusted data. Never authorization. |
| Telegram | Untrusted for confidentiality. |
| Other local processes of the same user, including coding agents | **Not defended against.** |

## Threats and current status
"Enforced" means a check in the TALOS process with tests. It never means operating-system
isolation.

| Threat | Status | Control or gap |
|---|---|---|
| Restricted, unclassified or secret data sent to cloud | Enforced | Policy floors; no grant overrides them. |
| Data sent to an unregistered or disabled destination | Enforced | Deny by default. |
| Cross-domain access by a task | Enforced | Task domain scope. |
| Over-broad, expired, revoked or replayed approval | Enforced | Exact scoping, expiry, single use, no id reuse, also across restarts: spent and revoked ids are kept for good. |
| A provider called without a saved record | Enforced on the dispatcher route | The decision, grant spending and attempt commit in one transaction first; if the commit fails there is no call. The dispatcher refuses grants and a journal that do not share one database, and the attempt cannot join a caller's open transaction. |
| Anything running again after a crash | Enforced | Restart marks unfinished attempts interrupted; there is no resume command and no grant is returned. |
| Content or error text in the database | Enforced by schema | Typed columns, checks on closed values, no free-text column; a synthetic-marker test searches the database, WAL and shared-memory files. |
| A damaged or missing database silently replaced | Enforced | Integrity and foreign key checks at startup; a database that is missing, empty or without migrations is refused once `memory/initialized` exists (written after the first migration commits), and also beside leftover content or sidecar files; nothing is repaired. |
| Changed or missing content files | Enforced | Digest verified on every read; the work that needs them is blocked and the files are reported, never deleted. |
| Grants revived or created by editing the database | **Open** | Anything running as your user can edit the database. The isolation gate must show that workers cannot reach the state root. |
| Restoring an older database copy | Guarded only through Phase 8 API | Supported restore publishes only sealed ciphertext with no runnable database; both durable openers refuse quarantine. No activation exists. Manually copying raw databases remains unsafe; future activation must reconcile deletions, revoke grants and prevent replay. |
| Content changed after approval | Enforced | Digest of the bytes actually delivered. |
| Content reaching a provider unchecked | Enforced on the dispatcher route only | Every item, including the instruction, is authorized together; no unlabelled text field. |
| Malformed or hostile provider replies and events | Enforced | Exact types and ranges; exception messages never read; bounded events. |
| Provider lowering a label | Enforced against changes to what it receives | Output label fixed before the call; providers get copies. |
| A provider call that never ends | Partly | Deadline and cancellation; subprocess runs are stopped and cleaned up. An in-process provider ignoring cancellation still blocks. |
| A request choosing the program, arguments or environment | Enforced | Fixed specifications; content only on standard input; no shell; empty starting environment. |
| Processes left running after a run | Partly | The process group is ended and verified. A process that leaves the group escapes; one holding an output pipe is noticed. |
| Capacity reused while a worker may still run | Partly | Held without evidence, also after restart. Holds depend on run records that the same user can edit. |
| Signalling an unrelated process | Enforced | Only the supervisor signals, only its own group, only while the leader is uncollected. |
| Runaway output, CPU, files or descriptors | Partly | Streaming output cap, deadline and basic resource limits. No memory or process count limit. |
| Path traversal, symlink, hard link, special file escapes | Enforced for vault reads, except mount aliases | Component-by-component open without following symlinks. |
| Config file swapped or redirected while loading | Partly | Containment is checked by path, separately from the opened file. |
| Vault, state or config placed in the checkout or each other | Checked at load | Identity-based overlap and Git checks. |
| Content leaking through errors or logs | Partly | Payload excluded from repr and serialization; errors omit values and paths. There is no logging system yet. |
| Secrets committed to Git | Backstop only | `.gitignore` and a pattern scan of current files. History is not scanned. |
| Tests contacting a live service | Partly | In-process socket guard; subprocesses are not covered. |
| A worker or other process reading the vault directly | **Open** | Needs separate users, sandboxing and mounts (isolation gate). |
| Provider CLI reading its own credentials or loading ambient connectors | **Open** | Part of the isolation gate. |
| Network exfiltration by a worker | **Open** | Egress control needed before live use. |
| Trusted code mislabelling content, calling a provider directly or using loaded vault items unchecked | **Open** | Python cannot prevent it; rely on review and tests. |
| Dependency or supply chain compromise | Partly | Few dependencies, locked hashes; no auditing. |
| Disk theft, backup exposure | Partial | Phase 8 uses authenticated encrypted backups with separate symmetric keys. Host disk/swap encryption, key custody, target media and restore activation remain unverified. |

## Known limitations
- Phase 4: "Cancelled · destination held" means the attempt's destination has a run whose
  cleanup is unconfirmed. Run records are not tied to attempts, so it does not prove this
  exact worker is still alive, and a hold from an earlier run on the same destination also
  shows.
- Phase 4: a task waits for its chosen destination when that destination is busy, even if
  another eligible destination is idle (D-035). Paused destinations are skipped.
- Phase 4: a grant changed outside the running scheduler is noticed only when the caller wakes
  it (no command runs the scheduler yet). A denied task is not checked again until a grant
  change or an owner decision.
- Phase 4: fairness is bounded by aging (one point per 10 minutes, capped at 9), not exact.
  Tasks that become ready at the same moment with the same priority run in id order.
- Phase 4: any database or state error stops the scheduler and is raised; in-flight work is
  cancelled and its attempts recorded interrupted. Damaged content is reported per task as
  `content_damaged` and only the owner resolves it.
- Phase 4: vault files cannot yet be task inputs; only stored task text and dependency drafts.
- Labels are only as correct as whoever writes the manifest. Nothing detects a secret
  mislabelled PUBLIC.
- Anyone who can run code in the process can create grants. There is no owner
  authentication yet.
- The config file is opened by path, refusing a symlink only as the final component.
  Containment in the config root is then checked by resolving the path again, so it is not
  bound to the file that was read. A concurrent change to the path can defeat it.
- The vault reader compares device numbers, which detects another filesystem but not a
  mount (for example a Linux bind mount) of a directory on the same filesystem.
- Root checks happen at load time. Apart from the vault root's identity, later changes are
  not detected. Permissions of parent directories, files inside roots, macOS ACLs and
  repositories nested inside the vault are not inspected.
- A revocation that arrives after authorization may not stop the current call, even with no
  suspension in between. It applies from the next check. Nothing sent can be recalled.
- The vault reader hands labelled content to any trusted caller. Using it without the
  dispatcher is a mistake that source checks catch only partly.
- An in-process provider that ignores cancellation and never returns blocks its call.
- A program that starts its own session leaves its process group. If it keeps an output pipe
  open the run is held; if it closes them it is **not detected**.
- "Cleanup confirmed" means the managed process group no longer exists, nothing more.
- If the supervisor is lost, a program may keep running until it ends or the owner stops it.
  If the supervisor and TALOS are both killed, programs survive.
- A crash of TALOS leaves a record even when the supervisor cleaned up; the owner releases it.
- A reused process group id delays a release until that group ends.
- Cleanup runs after the deadline, so a call can end well after it: up to the report, exit
  and drain timeouts (15, 15 and 2 seconds by default) in the worst case.
- A program runs as your user: it can read and write your files, including run records, and
  use the network. A private working directory is not isolation.
- Resource limits are partial. Linux process watching is written but unverified.
- Fakes show that the contract behaves, not that a real CLI can satisfy or be confined by it.
- For in-process providers the output limit applies after a reply exists in memory.
- Decisions include content digests, which could confirm guesses about very short content.
  Treat decision records as private.
- Expiry relies on the system clock. Standing grants have no maximum lifetime.
- Decisions are now recorded with their content digests and grant ids. Treat the database as private; digests can confirm guesses about very short content.
- The database and content files are not encrypted by TALOS, and purged content is deleted, not securely erased: copies may remain on disk or in backups.
- Restoring an older database also makes startup delete content files that its rows do not know (files without a row are removed at startup).
- A cancelled attempt is saved as interrupted whether the caller or a shutdown cancelled it. It may have reached the provider; a spent grant stays spent.
- If saving an outcome fails the caller gets an error and no draft; the task shows `running` and the attempt `calling` until the next start marks them interrupted.
- A task gets one attempt (Phase 4 adds retries). An interrupted task and its goal stay until Phase 4 can resolve them, so they are never purged.
- The deadline now starts after the attempt is committed: time spent authorizing and committing does not count against it.
- One TALOS process at a time (a lock). Owner commands need TALOS stopped. Writes briefly block the event loop; the integrity check at startup reads the whole database.
- `fullfsync` helps on macOS; durability on the owner's Ubuntu machine is unverified.
- A malformed row that passes the checks (for example an unparseable time) makes the grant store or records raise; a row that breaks a check stops startup.
- The contents of memory (payloads) are not wiped.
