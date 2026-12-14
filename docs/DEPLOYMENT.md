# Offline deployment and recovery rehearsal

**Synthetic data only. Phase 6 and 7 are integrated for offline rehearsal. Live deployment remains unapproved.**
The [implementation contract](design/phase-8-plan.md) defines the format, key custody,
lock sequence, quarantine boundary and limits. The [original design](design/phase-8-deployment.md)
describes the eventual host acceptance criteria. [SAFETY](SAFETY.md) remains normative.

## Local offline commands

Use the existing four-root configuration, with private physical paths outside the code
checkout for state, configuration and vault. Do not use production data or credentials.
Create backup and quarantine parent directories separately with mode 0700. Commands
run as the state owner, never root. The first install must explicitly initialize
synthetic state using the current application APIs; maintenance never initializes it.

The following are command shapes, not an installer. Replace every uppercase placeholder
with an absolute physical path or the exact release commit. Do not place key bytes in
arguments, environment variables, logs or chat.

```text
python -m talos.operations check CONFIG
python -m talos.operations keygen CONFIG --key CONFIG_ROOT/recovery.key
python -m talos.operations backup CONFIG --key CONFIG_ROOT/recovery.key --output BACKUPS/new-snapshot.talos-backup --release COMMIT
python -m talos.operations quarantine CONFIG --key CONFIG_ROOT/recovery.key --source BACKUPS/new-snapshot.talos-backup --output RESTORES/new-quarantine --release COMMIT
```

`check` validates current roots, schema and referenced content read-only. It reports
state validity only; it does not claim host security, service readiness or interface
health. It refuses pending migrations, damaged/missing state and inhibition. All
maintenance errors are fixed operational messages. Inspect privately rather than
printing raw exceptions or file contents to a journal. Backup never overwrites a name.
The quarantine command never restarts a service, extracts active state or sends messages.

Backups include private files under `memory/`, `runs/`, `work/` and `workspace/`,
including unimported edits and Git history. Active locks and `runtime/` are excluded.
Stop TALOS and all editors first. For older checkpoints with shared permissions,
inspect the goal and run `talos workspace repair <goal>` with the same configuration.
Repair restricts permissions in that goal only. Resolve links, mounts, unreadable
directories and ownership issues separately. Keep the backup checks enabled.

Before backup on a service host follow the persistent mask/stop/lock protocol in the
implementation contract. Keep writers stopped for the full operation. An interrupted
backup leaves `.talos-maintenance`; do not remove it merely to make startup work.
Back up the random recovery key separately under the owner's control and test the
copy in an isolated rehearsal. Never put it on the same backup medium. The shared key
authenticates possession, not distinct authorship; a key compromise invalidates that
trust assumption. Missing keys and later deletion history cannot be reconstructed.

## Ubuntu preparation — not performed

Record Ubuntu release/architecture, Python, SQLite, cryptography and systemd versions.
Use Ubuntu 24.04 LTS as the documented target, subject to actual hardware and owner
choices. Confirm LUKS/encrypted filesystem coverage for code-adjacent temporary storage,
state, configuration, backups, swap and crash handling. Owner unlock after boot is the
default. Record required mount UUIDs and verify them before any service start: path
existence and `RequiresMountsFor` alone cannot prove the expected encrypted device is
mounted. Missing media must stop startup, never create replacement roots.

Create a dedicated `talos` uid/group with no interactive login, sudo, container access
or access to the administrator's home. Provision a pinned physical release path under
an administrator-controlled parent. Existing root validation requires the code root
to be owned by the service uid; retain that check and enforce read-only access inside
the unit. Verify release contents against the approved commit and installer-held digest
manifest before use. Record the locked dependency set. Do not use a `current` symlink.
Ensure the Python interpreter and environment are available outside protected home
directories; a development virtualenv symlink to Homebrew is not a deployable release.

Configuration is service-owned 0700/0600, read-only to the unit. State is 0700 writable.
Vault is empty synthetic 0700 and read-only. No provider credentials are installed.
Quarantine and backup keys must not become worker inputs or mounted worker directories.
Child processes sharing the uid are still not isolated from trusted state; the separate
isolation gate is mandatory before any live worker or personal data.

## Synthetic supervision

The [unit template](../deploy/systemd/talos-rehearsal.service.in) is deliberately not
installable as a production service and has no automatic enablement section. Substitute
only simple reviewed absolute physical paths for `@RELEASE@` and `@STATE@`; reject spaces,
percent specifiers or other unit syntax in substitutions. Validate the resulting unit
with the installed systemd version before running on an authorized test host.

It runs `python -m talos.operations.rehearsal STATE`, a foreground harness that takes
the existing locks, reports readiness and releases locks on SIGTERM. It starts no
scheduler, transport or provider. Fixed markers are `rehearsal_ready`, `rehearsal_stopped`
and `rehearsal_blocked`; permanent failures exit 78 and prevent restart. `Type=exec`
only reports executable startup; it is not application readiness. The template has
no implemented startup watchdog/heartbeat and must not stand in for Phase 7 health.

On Ubuntu test read denial for private homes/devices, write denial for release/config,
network denial, permission failures, restart limits, owner stop remaining stopped,
SIGTERM and forced cgroup cleanup with fake descendants. The local process tests cover
the harness itself, not systemd or worker isolation. Verify host core-dump suppression
and journal retention independently. stderr is suppressed in this rehearsal; do not
copy this into production without designing safe failure visibility for Phase 7.

## Restore, retention and upgrade

Start with network disabled and no credentials on an encrypted isolated target. Supply
the exact expected release and separately recovered key. Authenticate and validate into
a new sealed quarantine, preserving any existing target and active state. Record elapsed
time, versions and success/failure codes without private payload. Compare retained file
digests, held-run evidence and the independent deletion record before future history
access. A successful quarantine round trip is not a successful return to active service.
Keep the archive sealed. The [future activation procedure](design/phase-7-deployment-contract.md)
is a design only. No command in this release activates a restored archive.

The main content retention policy covers 30 days for ended-goal content, 180 days for
history, with unfinished work and permanent grant identifiers preserved. Keep pending decisions and workspace edits protected when scheduling any future purge.
Seven daily/four weekly encrypted backups are a proposal only. Expire pre-upgrade,
drill and interrupted staging copies explicitly. Backup rotation can retain deleted
content; deletion is not secure erasure. No retention timer or automatic upload exists.

For a future upgrade, inhibit/stop, verify a snapshot, stage a fresh pinned release,
test the exact migrations on an isolated synthetic copy, and validate before switching
paths while stopped. Binary-only rollback is allowed only with proven schema compatibility.
An incompatible or failed migration stays inhibited; use sealed quarantine, not an
older executable against a newer database. No automatic update/rollback code is provided.

## Private administration and power acceptance

Before changing remote access, prove the local recovery console. Restrict Tailscale
administration and SSH to owner devices/identity through explicit tailnet policy and
host firewall rules; test unauthorized peers and public IPv4/IPv6 clients are denied.
No dashboard, public listener, webhook, port forwarding or public sharing. Tailscale
failure must leave local recovery available. These are host tests, not local claims.

Record encryption unlock arrangements, time synchronization, clock correction, actual
lid/sleep behavior, thermal safety, battery exhaustion and UPS/AC recovery as applicable.
Do not change lid settings without the owner's hardware-specific approval. Test restart
after unlock, sleep/reconnect and missing encrypted mounts using synthetic state only.
The proposed 24-hour RPO and two-hour restore target depend on data size and storage;
neither has been measured on a target host.

## Required integration evidence

| Dependency | Evidence and remaining work |
|---|---|
| Phase 6 | Synthetic round trip covers private Git history, local edits and pending decisions. Verify deletion records before any future activation. |
| Phase 7 | Local tests cover service exclusion, runtime omission and rejection of held state by control and CLI paths. Live recovery and a fresh Telegram boundary remain untested. |
| Restore activation | Owner reconciliation and independent deletion records, permanent holds carried forward, grants revoked, requests superseded, restored work nondispatchable, fresh explicit authorization. No activation until separately approved and tested. |
| Ubuntu | Mount/encryption proof, actual service restrictions and restart, descendant cleanup, firewall/tailnet denial, boot/power tests, independent encrypted media and timed disaster-recovery drill. |

Track remaining work in [PROGRESS](PROGRESS.md). Merging into main, deployment and live use require
separate owner approval. Do not merge, push or remove the Phase 8 worktree.
