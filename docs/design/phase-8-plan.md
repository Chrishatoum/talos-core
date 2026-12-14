# Phase 8 implementation contract

**Integration update, 2026-12-14.** P8-07 through P8-11 extend the original scope
below to include Phases 6 and 7 in offline rehearsal. The [runbook](../DEPLOYMENT.md)
describes the current inventory and remaining host checks.

Direction approved by the owner in this session, including the refinements below.
This is independent offline delivery from base `7f8ba5b` on `phase-8`, not approval
to integrate Phase 6/7, deploy, enable providers or onboard personal data.

## Delivery order and decisions

1. Establish branch and clean worktree; run the existing suite and static checks.
2. Make quarantine the first boundary: no runnable restored tree and no activation API.
   Add inhibition checks to both existing durable openers, before and after locking.
3. Settle authenticated encryption and key handling before the snapshot format.
4. Specify and test the two existing locks, startup race, persistent interruption
   marker and no-overwrite publication. Keep actual systemd control administrative.
5. Build bounded stopped-state snapshots, authenticated verification and sealed restore.
6. Supply a synthetic foreground lifecycle harness, offline unit template, and runbook.
   Only report current state validity; application readiness, heartbeat and interface
   health remain Phase 7 contracts.
7. Test adversarial files, corruption, authentication, races, interruption and privacy;
   run the full suite, Ruff lint/format and strict mypy; obtain a fresh independent
   review and fix blocking findings. Update progress/decisions and commit locally.

## Authenticated backup format v1

Use the maintained `cryptography` dependency, locked in the project, and its
AES-256-GCM-SIV implementation. No custom cipher or shell encryption wrapper.
The 32-byte randomly generated symmetric key is both the encryption and
authentication key. Anyone holding it can forge backups: this is not an assertion
of a distinct signer's identity. Checksums alone are not authentication.

Envelope: ASCII `TALOS-BACKUP-1` plus NUL, a random 12-byte nonce, then the library's
ciphertext with its full 16-byte authentication tag. The magic/version is associated
data. The entire JSON manifest and payload are encrypted and authenticated together.
Authenticate successfully before parsing JSON or SQLite. Wrong key, altered header,
nonce, ciphertext, tag, truncation and appended bytes all fail closed.

Key generation exclusively creates a 0600 file inside the private configuration
root; it never prints the bytes. Generate a separate key for each installation or
rotation. Keep an independent recovery copy under the owner's control, separate
from the backup destination. Retain the old key until all corresponding backups
expire. A lost key means an unrecoverable archive. A compromised key requires a
new trust decision and rotation, not automatic acceptance of old archives. No
passphrase derivation, public recipient keys, key service, cloud upload or credentials
are introduced. Use ephemeral random keys in tests only. Python cannot promise
erasure of key/plaintext memory; encrypted swap and disabled core dumps are host gates.

The plaintext has a strict version, expected 40-character release commit, timestamp,
schema version, file/directory inventory, owner permission bits, sizes, SHA-256 digests,
base64 payloads and a standalone consistent SQLite image. The release is supplied by
the trusted installer/operator and compared to the expected release at restore; it is
not independently attested by the running Python package. Installation must establish
the package/release relationship before invoking these commands.

This small offline format is deliberately bounded: at most 10,000 entries, 32 MiB of
decoded state including the extra SQLite image, and 64 MiB of plaintext JSON. It is
not a streaming archive. Memory use is several times the payload size. Larger state
requires a separately reviewed streaming/tooling design, not raising limits blindly.

## State inventory and lock protocol

Current roots included: `memory/` (database, initialized marker, content and any SQLite
sidecars), `runs/` (held records and release log), and `work/` (all private worker
files and owner edits). Empty directories and owner modes are preserved. Only the two
active `lock` files and the maintenance marker are omitted. No scratch classification
is assumed safe to omit. Unknown top-level state is refused until its semantics are
integrated. Code, configuration, recovery keys and vault are outside this inventory.

Reject symlinks, hard-linked files, special files, wrong ownership, group/other access,
privileged modes, foreign devices, detected mounts, changing trees and excessive sizes.
Linux mountinfo is also checked for same-filesystem bind mounts. Permissions and mount
controls still need host verification; these checks do not defend against a malicious
process with the same uid. Owner editors and uncontained workers must be stopped.

Host protocol, performed by the administrator, outside this library:

1. Record whether the service was running and already inhibited. Persistently mask the
   service and all start triggers. Verify the mask, then stop; verify inactive state,
   no pending start job and an empty cgroup. A local unit installed at the mask path
   needs a reviewed packaging arrangement; do not delete a local unit to force masking.
2. As the service uid in the same restricted environment, acquire the existing database
   lock through read-only `Database.open`, then the existing run-ledger lock directly.
   The latter does not load/clean records. If either is held, fail before capture.
3. Write and sync `.talos-maintenance` while both locks remain held. Database and ledger
   openers recheck this marker after taking their locks. A racing normal start either
   wins a lock (maintenance refuses), loses a lock, or observes inhibition. No secondary
   lock namespace, and no double acquisition of the database lock.
4. Validate, capture, authenticate and verify, publish without overwrite, verify from
   disk, and compare the source again. Keep both locks through all these steps.
5. On success remove and sync the maintenance marker before releasing locks. Failures
   before completion leave it in place across reboot. If clearing/synchronization
   fails, recreate inhibition best-effort while locks remain held. A crash during
   completion or a persistent storage failure still requires the independent host mask.
6. Keep the host mask until the operation and source integrity are confirmed. Restore
   only the previous running state; an owner-stopped service remains stopped. A failed
   operation gets local investigation, never an automatic unmask/restart.

Before application marker creation, a crash releases the kernel locks and no snapshot
exists; the persistent host mask still prevents starts. Failed marker clearing is also
an error. Inhibition clearing after a failed operation is a supervised administrative
procedure, not an application escape hatch. Under a verified host mask and with all
writers stopped, preserve a copy of the marker, remove it, run the read-only check and
inspect holds; recreate inhibition on any failure. Do not do this to a quarantine.

Publication writes only ciphertext to a private staging directory on the destination
filesystem, syncs it, creates the final name atomically without overwrite, and syncs
the directory. A crash may leave a private staging copy or a complete final copy,
never a partial final file replacing an old backup. Require hard-link support and
test fsync durability on the target filesystem. Interrupted staging copies are private
ciphertext and need explicit expiry alongside backups.

## Restore boundary

Authenticate and validate in memory, including SQLite integrity, foreign keys,
exact migration checksums and all live content digests. The in-memory SQLite image
is a logical backup; the raw database and sidecars are retained as separate original
evidence, not a supported activation representation. Restore never opens them writable.

Publish a fresh directory containing only the encrypted archive, a quarantine marker
and fixed verification status. No plaintext database, workspace, permission or callback
is exposed. There is no extraction/activation command. Both state openers reject the
marker, including inherited markers. Even if an administrator removes it, the package
has no runnable restored state. This supersedes selective revocation as the initial
restore defense. Old grants remain historical bytes inside the sealed archive, not
usable authorizations. A copied raw database outside this API remains unsafe.

Authentication does not establish freshness: a valid older archive can be replayed.
History stays sealed until independent deletion records, later decisions and holds
are reconciled. Phase 6/7 must define and test any future activation procedure, including
revoking restored grants, superseding approvals, preserving holds, preventing all
restored task dispatch, and establishing a fresh interface update boundary. No feature
here claims those integrations or full disaster recovery are complete.

## Acceptance split

Offline acceptance: synthetic snapshot/quarantine round trip, source preservation,
in-memory integrity checks, no runnable restore, zero network code in operations,
fixed command errors, existing lock races, persistent crash inhibition, key/tamper and
unsafe-tree rejection, real-process rehearsal stop/kill behavior and complete checks.

Deferred: Phase 6 workspace/deletion schema, Phase 7 lifecycle/replay integration,
actual systemd/cgroup isolation and descendant cleanup, mount identities/encryption,
private administration, hardware power/reboot drills, live recovery and measured RPO/RTO.
No scheduled purge, backup timer, heartbeat service or provider login is enabled.

References checked for design, not target-host proof:
[cryptography AEAD](https://cryptography.io/en/latest/hazmat/primitives/aead/),
[systemd 255 execution controls](https://www.freedesktop.org/software/systemd/man/255/systemd.exec.html),
[systemd 255 service lifecycle](https://www.freedesktop.org/software/systemd/man/255/systemd.service.html),
[systemctl masking](https://www.freedesktop.org/software/systemd/man/255/systemctl.html).
