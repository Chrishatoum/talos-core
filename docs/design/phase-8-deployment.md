# Phase 8 — Ubuntu hardening and deployment

**Draft for owner review · 13 December 2026**
Base `main` at `60c70fc`. Phase 6 workspace and Phase 7 service integration are
pending dependencies. This document proposes behavior. It records no deployment,
security approval or successful host test.

## What the owner should be able to do

After a reboot, unlock the encrypted host, connect privately, and tell whether
TALOS recovered, needs a decision or has stopped. If the disk fails, restore a
consistent set of drafts and history on a replacement host without repeating a
job, reopening a permission or sending a message. Prove both journeys with
synthetic data before considering real work.

The acceptance criteria come from [PHASES](../PHASES.md). [SAFETY](../SAFETY.md)
and the [threat model](../THREAT_MODEL.md) apply throughout. A passing Phase 8
does not clear the separate isolation gate. Keep the real vault, provider CLIs,
personal data and live credentials out of these tests. No public listener,
dashboard, automatic login, external mutations or automatic software updates
by TALOS. Existing host security updates remain an administrator responsibility.

## Runtime and trust boundaries

```
Owner device ── private tailnet ── SSH as administrator
                                      │
                        systemd and restricted maintenance commands
                                      │
                      talos.service under dedicated uid
                       ├─ Phase 7 application lifecycle
                       ├─ Nexus / Sentinel / Forge with fake workers
                       └─ private state under one exclusive owner

Stopped service ── locked offline snapshot ── encrypted independent storage
                                                      │
                                     isolated restore drill, network off
```

The administrator installs releases and controls systemd. The service account
has no interactive login, sudo, container-management privileges or access to
the administrator's home. Maintenance runs the trusted CLI as the service uid
with the same paths and restrictions. Never run the application as root.
The administrator can read local data and is inside the trust boundary.

| Root | Proposed target | Access and contents |
|---|---|---|
| Code | `/opt/talos/releases/<release>` | Service-owned directory under an administrator-controlled parent, read-only to the service and maintenance processes. Include the installed package and pinned environment inside the release. |
| Configuration | `/etc/talos` | Private directory owned by the service uid, 0700. Configuration 0600, mounted read-only for the service. Keep provider credentials absent. |
| State | `/var/lib/talos` | Service-owned 0700, writable. Includes SQLite, content, run records and authorized Phase 6 workspaces. |
| Vault | `/srv/talos-vault` | Service-owned 0700, empty synthetic directory, read-only. Never bind the owner's vault here during this phase. |

Use absolute physical paths with no symlink components. The current
`sentinel/roots.py` checks the uid of **all four** roots, including code, and
checks that the running package sits under the code root. A release pointer
such as a symlink named current would fail. Pin the exact path in both the unit
and private configuration. Verify the release manifest before use and test
write denial under the actual unit. Service ownership still permits changes
from an unconstrained process with that uid. Stronger release ownership would
need a separate change to root validation. Never weaken it during installation.

## Install and start

1. Record target Ubuntu release and architecture, Python and systemd versions,
   available disk, encryption coverage including swap, time synchronization,
   filesystem and mount identities, and the actual lid and power behavior.
   Verify compatibility with the locked dependencies on that host. Stop on
   missing encrypted mounts rather than creating empty replacement roots.
2. Stage the approved commit and locked dependencies in a fresh release.
   Keep network access for provisioning separate from runtime. Validate ownership,
   modes and the four roots as the service uid. Do not initialize an existing
   installation when its database is missing. Require an explicit first install.
3. Validate configuration, then check existing state read-only under the
   application lock. Route incompatibility, corruption or pending schema changes
   to maintenance. Migrate only in an explicit upgrade after a tested backup.
4. Start a single foreground process. Acquire the existing runtime lock before
   opening writable state and retain it until shutdown. Run normal recovery
   once, inspect held runs and pending cleanup, then start scheduling and the
   enabled interface. Never launch an interrupted attempt automatically.
5. Report readiness only after recovery and local service initialization.
   An interface outage is visible separately. No interface outage may enable
   an unapproved fallback or bypass a disclosure grant.

### Contract with Phase 7

Use one application entry point, one scheduler and one lock. Phase 7 supplies
the final invocation, startup and shutdown hooks, update deduplication, and
interface health signal. Phase 8 supplies supervision and the operating
environment. Until those interfaces exist, validate the unit with a synthetic
foreground harness. Do not guess a production command or install a placeholder
as a working service.

The default rehearsal runs with network access disabled and fake transport.
A separately enabled Phase 7 Telegram profile may use outbound long polling
only after Phase 7 controls and target egress policy are verified. No webhook
or inbound application port. Keep bot credentials out of arguments, source,
logs, unit text and state archives. Use the approved private credential handoff
once Phase 7 defines it. Preserve its owner checks and local sensitive review.
Provider networking stays disabled in both profiles.

## Supervision and operational visibility

Proposed systemd settings, subject to verification on the installed version:

- A system unit with a fixed user and group, restrictive umask 0077, absolute
  executable and config paths, no shell, no ambient capabilities, no privilege
  escalation, private temporary storage and devices, protected home and system
  directories. Limit persistent writes to state. Test Git checkpoints and fake
  worker cleanup under these restrictions. Child workers still share the uid.
- Use notify readiness only with an implemented notification hook. Otherwise
  use exec startup and separately report application readiness. Restart on
  unexpected failure after 10 seconds, with at most three starts in five minutes.
  Permanent configuration, integrity, missing-mount and lock failures stop
  with a stable reason and require intervention. Never spin on bad state.
- On SIGTERM stop new intake and dispatch, drain or cancel through the existing
  application shutdown path, close the database and release the lock last.
  Propose 90 seconds before systemd terminates remaining processes in the unit.
  Test both graceful exit and forced termination with fake descendants.
- An explicit owner stop stays stopped. Before maintenance, inhibit new starts,
  stop, verify the unit is inactive and take the shared application lock.
  Coordinate CLI operations without taking that lock twice. Preserve the
  previous running state. A failed restore or migration leaves startup inhibited
  across reboot until explicitly cleared.
- The owner inspects unit state and private local health output. Report release,
  readiness, last event-loop heartbeat, interface status, held-run count,
  low storage, overdue backup and fixed error codes. A waiting approval is
  healthy. A stalled loop must become visibly unhealthy even if the PID lives.
  Proposed heartbeat every 30 seconds, stale after 120 seconds. Test blocked
  startup and a hung loop. Use an independent timeout for startup.
- Send only allowlisted operational fields to the journal. Suppress raw worker
  output, exceptions containing content, command arguments, tokens, prompts,
  diffs and paths. Disable application core dumps and verify host crash handling.
  Check logs with synthetic markers during success, failure and recovery.

### Private administration and host power

Use Tailscale for administration from authorized owner devices. Restrict SSH
to the intended identity and host through explicit tailnet policy and host
firewall rules. Verify an unauthorized peer and a non-tailnet client cannot
connect over IPv4 or IPv6. Keep a tested local recovery console before changing
remote access. No public SSH, forwarded application ports or public sharing.
Tailscale failure leaves the owner able to recover locally.

Use encrypted storage with owner unlock at boot as the conservative default.
Automatic service startup begins after unlock. Do not promise unattended
recovery from power loss. On laptops, test lid close on AC, battery loss,
thermal safety and low-battery shutdown. Change lid behavior only with owner
approval and adequate cooling. On desktops, record firmware AC recovery and
UPS behavior if available. Test reconnect after sleep and clock correction.

## Backup, restore and retention

### Capture a consistent snapshot

Prefer a short scheduled maintenance window over a live copy. SQLite, loose
content and edited workspace files must represent one recoverable point.
Propose nightly encrypted snapshots to independent owner-controlled storage,
plus a pre-upgrade snapshot. Initial target is at most 24 hours of lost changes
and a restore drill under two hours after replacement hardware and keys are
available. Measure both before accepting them. No automatic cloud upload.

1. Use the maintenance procedure above. Close workspace editors, quiesce all
   writers and reject a changing tree. Validate the database and referenced
   content. Record outstanding holds without releasing them.
2. Under the lock capture the complete stopped state, including SQLite sidecars
   present, content, held-run evidence, pending deletion records and authorized
   workspace history. Include unimported owner edits as private data. Inventory
   runtime paths before implementation. Exclude transient sockets, active lock
   files and disposable scratch only after proving recovery does not need them.
   Reject unsafe links, unexpected mounts and special files. Never follow paths
   into another root. Keep release metadata and a non-secret config checklist.
   Reprovision secrets independently. Exclude the vault, config root and code.
3. Encrypt and authenticate the archive and manifest before leaving encrypted
   storage. Keep recovery keys separately under owner control. Include schema,
   release, snapshot time, file sizes and digests inside the encrypted manifest.
   Publish a completed snapshot only after verification. A partial copy must
   never replace the previous verified backup. Test missing media, full disk,
   bad key, tampering and interruption. Report failed or overdue backups locally.
4. Restore the original service state after a backup failure only if source
   integrity is confirmed. Retain the last known good backup. Schedule regular
   isolated restores. A successful archive command alone proves no recovery.

### Restore without replay

A restore can roll back consumed grants, cancellations, decisions, deletion
records and Telegram update offsets. A backup cannot prove what happened after
it was taken. Treat every restored snapshot as **quarantined**.

1. Start on an isolated encrypted target with normal startup disabled, no
   credentials and no network. Verify the authenticated manifest before
   extraction into a fresh private directory. Reject traversal, links, invalid
   ownership, unexpected schema and missing files. Leave current state intact.
2. Match the release. Check database integrity and content digests read-only
   before writable recovery. Compare workspace bytes and Git history. Preserve
   unimported edits and held-run evidence. Never release a hold from a backup.
3. In offline recovery revoke all restored grants, supersede open approval and
   disclosure requests, and prevent dispatch of restored work including accepted
   dependencies. Preserve decisions as history. Reconcile interrupted attempts
   without rerunning them. Do not poll Telegram, replay callbacks or flush an
   outbound queue from restored offsets.
4. Default to **history-only recovery**. Open a fresh active state only after
   owner reconciliation of outstanding work, holds and deletions. Carry forward
   blocks on unresolved destinations. Require fresh owner authorization for any
   re-created task. Before reconnecting, drop the restored outbox and draw the
   fresh Telegram update boundary defined in `phase-7-deployment-contract.md`
   (discard and confirm every waiting update without executing it). If any of
   these controls is unavailable, remain offline.
5. Compare against the owner's independent deletion record before exposing
   recovered history. If later deletions cannot be established, keep the
   archive sealed for owner reconciliation. Record the drill result and elapsed
   time without copying private data into the repository.

### Retention and release changes

Preserve current defaults of 30 days for ended-goal content and 180 days for
history. Confirm final Phase 6 exemptions for pending decisions and durable
workspace cleanup before enabling scheduled purge. Retain spent and revoked
identifiers as required by the existing policy. Test pending cleanup across a
crash. Proposal for backups is seven daily and four weekly snapshots, with
explicit expiry of pre-upgrade and drill copies. Backups may retain purged
drafts until rotation. Disclose that window before enabling backups. Deletion
is not secure erasure. Set a separate bounded journal policy on the host.

For upgrades stop intake, make and verify a snapshot, stage the next release,
validate the exact migration sequence on a copy and run a synthetic smoke test.
Switch paths while stopped. Roll back binaries alone only when the state remains
compatible. Otherwise follow quarantined restore. Never point an older binary at
an incompatible migrated database or silently revert to stale authorizations.

## Evidence required for sign-off

| Drill | Passing evidence |
|---|---|
| Fresh Ubuntu installation and reboot | Exact release, account, permissions and mount checks recorded. One process after unlock. Missing encrypted mount, wrong owner or corrupt config produces a visible stop. |
| Recovery | Kill during fake work, reboot, check interrupted status, no duplicate dispatch and preserved holds. Exercise stop, restart limit and maintenance contention. |
| Private access | Authorized owner succeeds. Unauthorized peer and public clients fail. No public application endpoint. Console recovery works. |
| Privacy | Synthetic markers absent from logs, process arguments, commits and unencrypted backup destinations. Service cannot modify code or config. |
| Restore | Restore to a clean target, verify every retained digest and workspace history, show zero outgoing actions, zero usable old grants and zero replayed approvals. Reject corrupted snapshots. |
| Retention | Pending decisions survive purge. Ended goals expire on schedule. Workspace cleanup resumes after interruption. Deleted content stays quarantined after restore. |
| Operations | Disk exhaustion, clock error, network loss, stalled loop, failed backup and power tests yield visible actionable status. Record actual recovery times. |
| Upgrade | Demonstrate compatible rollback and incompatible-schema refusal on synthetic copies. |

Keep host evidence redacted. Record tested versions, release hash, outcomes,
open risks and owner sign-off in PROGRESS when performed. A skipped host test
remains open. Before any future provider login, separately verify official CLI
behavior, subscription terms, privacy settings and supported manual OAuth.
Never extract tokens or use an unapproved paid fallback. The isolation milestone
requires target-host demonstrations and separate explicit owner authorization.

## Parallel delivery and decisions

Work independently on deployment templates, offline fixtures, preflight checks,
backup format and the recovery runbook in the Phase 8 worktree. Integrate the
approved Phase 6 and 7 changes later. Confirm final lock ownership, database
schema, workspace deletion, interface shutdown and deduplication behavior before
wiring a real service. No parallel edits to Claude's application files.

Owner decisions before implementation:

1. Confirm target Ubuntu version, hardware, disk encryption and whether someone
   can unlock locally after a reboot.
2. Choose the independent encrypted backup destination and recovery-key custodian.
   Approve the maintenance window, retention and recovery targets.
3. Approve the conservative history-only restore policy and owner-only private
   administration. Identify a local console recovery path.

Select backup tooling and exact systemd directives in the implementation plan
after checking target support. No new dependency is approved by this draft.

## Technical references

- [systemd service lifecycle and restart policy](https://man7.org/linux/man-pages/man5/systemd.service.5.html)
- [systemd execution environment and filesystem controls](https://man7.org/linux/man-pages/man5/systemd.exec.5.html)
- [SQLite WAL and associated files](https://www.sqlite.org/wal.html)
- [Tailscale access controls](https://tailscale.com/kb/1018/acls)
