# Threat model (Phases 0 and 1)

## Assets
Vault documents; credentials; runtime state; policy and configuration; the integrity of
approvals.

## Trust boundaries
| Party | Trust |
|---|---|
| Owner | Trusted. Sole source of authorization. |
| TALOS control plane (this code) and its dependencies | Trusted. Wires destinations, labels content, issues clocks. |
| Provider CLIs and models | Untrusted. No real adapter exists; fakes only. |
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
| Over-broad, expired, revoked or replayed approval | Enforced in memory | Exact scoping, expiry, single use, no id reuse. |
| Content changed after approval | Enforced | Digest of the bytes actually delivered. |
| Content reaching a provider unchecked | Enforced on the dispatcher route only | Every item, including the instruction, is authorized together; no unlabelled text field. |
| Malformed or hostile provider replies and events | Enforced | Exact types and ranges; exception messages never read; bounded events. |
| Provider lowering a label | Enforced against changes to what it receives | Output label fixed before the call; providers get copies. |
| A provider call that never ends | Partly | Deadline and cancellation; a provider ignoring cancellation still blocks. |
| Path traversal, symlink, hard link, special file escapes | Enforced for vault reads, except mount aliases | Component-by-component open without following symlinks. |
| Config file swapped or redirected while loading | Partly | Containment is checked by path, separately from the opened file. |
| Vault, state or config placed in the checkout or each other | Checked at load | Identity-based overlap and Git checks. |
| Content leaking through errors or logs | Partly | Payload excluded from repr and serialization; errors omit values and paths. There is no logging system yet. |
| Secrets committed to Git | Backstop only | `.gitignore` and a pattern scan of current files. History is not scanned. |
| Tests contacting a live service | Partly | In-process socket guard; subprocesses are not covered. |
| A worker or other process reading the vault directly | **Open** | Needs separate users, sandboxing and mounts (Phase 2 and 8). |
| Provider CLI reading its own credentials or loading ambient connectors | **Open** | Design needed before Phase 2. |
| Network exfiltration by a worker | **Open** | Egress control needed before live use. |
| Trusted code mislabelling content, calling a provider directly or using loaded vault items unchecked | **Open** | Python cannot prevent it; rely on review and tests. |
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
- A revocation that arrives after authorization may not stop the current call, even with no
  suspension in between. It applies from the next check. Nothing sent can be recalled.
- The vault reader hands labelled content to any trusted caller. Using it without the
  dispatcher is a mistake that source checks catch only partly.
- A provider that ignores cancellation and never returns blocks its call until Phase 2 can
  kill processes.
- Fakes show that the contract behaves, not that a real CLI can satisfy or be confined by it.
- The output limit is applied after a reply exists in memory; streaming limits come in
  Phase 2.
- Decisions include content digests, which could confirm guesses about very short content.
  Treat decision records as private.
- Expiry relies on the system clock. Standing grants have no maximum lifetime.
- Decisions are returned to the caller and not yet recorded.
- The contents of memory (payloads) are not wiped.
