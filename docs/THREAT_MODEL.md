# Threat model (Phase 0)

## Assets
Vault documents; credentials; runtime state; policy and configuration; the integrity of
approvals.

## Trust boundaries
| Party | Trust |
|---|---|
| Owner | Trusted. Sole source of authorization. |
| TALOS control plane (this code) and its dependencies | Trusted. Wires destinations, labels content, issues clocks. |
| Provider CLIs and models | Untrusted. None exist yet. |
| Documents, model output, messages, tool results | Untrusted data. Never authorization. |
| Telegram | Untrusted for confidentiality. |
| Other local processes of the same user, including coding agents | **Not defended against.** |

## Threats and Phase 0 status
"Enforced" means a check in the TALOS process with tests. It never means operating-system
isolation.

| Threat | Status | Control or gap |
|---|---|---|
| Restricted, unclassified or secret data sent to cloud | Enforced | Policy floors; no grant overrides them. |
| Data sent to an unregistered or disabled destination | Enforced | Deny by default. |
| Cross-domain access by a task | Enforced | Task domain scope. |
| Over-broad, expired, revoked or replayed approval | Enforced in memory | Exact scoping, expiry, single use, no id reuse. |
| Content changed after approval | Enforced | Digest of the bytes actually delivered. |
| Path traversal, symlink, hard link, special file escapes | Enforced for vault reads, except mount aliases | Component-by-component open without following symlinks. |
| Config file swapped or redirected while loading | Partly | Containment is checked by path, separately from the opened file. |
| Vault, state or config placed in the checkout or each other | Checked at load | Identity-based overlap and Git checks. |
| Content leaking through errors or logs | Partly | Payload excluded from repr and serialization; errors omit values and paths. There is no logging system yet. |
| Secrets committed to Git | Backstop only | `.gitignore` and a pattern scan of current files. History is not scanned. |
| Tests contacting a live service | Partly | In-process socket guard; subprocesses are not covered. |
| A worker or other process reading the vault directly | **Open** | Needs separate users, sandboxing and mounts (Phase 2 and 8). |
| Provider CLI reading its own credentials or loading ambient connectors | **Open** | Design needed before Phase 2. |
| Network exfiltration by a worker | **Open** | Egress control needed before live use. |
| Trusted code mislabelling content or bypassing the gateway | **Open** | Python cannot prevent it; rely on review and tests. |
| Dependency or supply chain compromise | Partly | Few dependencies, locked hashes; no auditing. |
| Disk theft, backup exposure | **Open** | Encryption and backup handling (Phase 8). |

## Known limitations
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
- A revocation that arrives between authorization and the hand-off to the recipient does
  not stop that one transfer.
- Decisions include content digests, which could confirm guesses about very short content.
  Treat decision records as private.
- Expiry relies on the system clock. Standing grants have no maximum lifetime.
- Decisions are returned to the caller and not yet recorded.
- The contents of memory (payloads) are not wiped.
