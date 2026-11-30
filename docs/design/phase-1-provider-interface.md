# Phase 1 design: provider interface

Status: **approved by the owner on 2026-11-29, conditional on three clarifications
(labels, diagnostics, deadline), now included.** Implemented on branch `phase-1`, awaiting
review; choices made while building are I-012 to I-016 in DECISIONS.md.

SAFETY.md stays normative. This design adds no live provider call and loosens no rule.

## Intent
Give TALOS one contract for asking an AI provider to read supplied text and return a draft,
and one controlled route to that provider. Later phases build execution, scheduling, routing
and review on it.

## Goals
- A provider contract with bounded input, output and time, and a standard result and events.
- One dispatcher through which every piece of content passes a Sentinel check.
- Fake providers for success, timeout, malformed response, rate limit, authentication error
  and unavailability, all passing one shared contract suite.
- A failing or missing provider yields a result, never a crash.
- Written findings on what each official CLI supports, before any real adapter is designed.

## Non-goals
Real adapters; subprocesses and isolation (Phase 2); persistence (Phase 3); planning,
routing, retries, concurrency limits or cooldowns (Phases 2 and 4); review (Phase 5);
approval interfaces (Phase 6); Telegram delivery (Phase 7); structured output schemas;
any tool use by a provider.

## Anti-goals
This phase has failed, even with passing tests, if:
- content can reach a provider through the dispatcher without being checked;
- the request has a free text field that carries no label;
- a failure silently retries or moves to another provider;
- unknown usage or retry time is reported as a number;
- an error, event or result representation exposes content.

## Constraints
Typed modules and strict mypy; asyncio; dependency injection; deterministic fakes; no new
dependencies (async tests use `asyncio.run`); synthetic data only; in-memory state.

## Approaches
| Approach | Trade-off | Outcome |
|---|---|---|
| A. Make the vault gateway's receiver asynchronous | Smallest change, but all content would route through the vault module, which would also run providers | Rejected |
| B. One dispatcher in `forge` checks all content, then calls the provider | One route and check for every kind of content; the vault gateway stops delivering | **Chosen by the owner** |
| C. Sentinel issues an approved envelope that providers accept | Separates preparing from running, but leaves a gap for revocation and the envelope can be forged by trusted code | Rejected |

## Components
| Module | Responsibility |
|---|---|
| `vault/gateway.py` | Only reader of vault files. `load(paths)` returns labelled, immutable items. No delivery, no recipients. All Phase 0 containment checks, size limits and the repeated-path refusal stay. |
| `sentinel/` | Unchanged. Decides on the exact bytes and spends single-use grants. |
| `forge/contract.py` | Provider protocol, request, reply, failure, event and usage types. |
| `forge/dispatcher.py` | The only caller of a provider. |
| `tests/fakes/` | Scripted fake providers, replacing the fake recipient. |

### Request
The caller gives the dispatcher:
- `destination_id`, `purpose`, task `scope`;
- `instruction`: one labelled content item (for example goal text);
- `vault_paths`: zero or more files, loaded by the dispatcher through the vault gateway;
- `context`: zero or more labelled inline items (for example earlier drafts);
- limits: timeout and maximum output size.

The provider receives a `ProviderRequest`: the instruction item, the context items (vault
files first, in the order given, then inline items), the purpose and the output limit. It has
no other text field, no tool or permission field, no paths and no grants. A real adapter must
send the item bytes only, not labels. Instruction and context stay separate so that adapters
can treat context as untrusted data.

### Labels
- The owner chooses or changes sensitivity, through a trusted interface once one exists.
  None exists yet. In Phase 1 trusted test code supplies synthetic labels, including the
  vault manifest.
- A missing classification is treated as RESTRICTED.
- Provider output inherits the highest input sensitivity. The dispatcher derives the label;
  `ProviderReply` has no label field, and nothing in provider-supplied text or metadata can
  set or lower one. No label is inferred from content.

### Provider contract
```python
class Provider(Protocol):
    async def run(self, request: ProviderRequest, emit: EventSink) -> ProviderReply: ...
```
- `ProviderReply`: output text and optional usage.
- `ProviderFailure` (exception): a failure status, optional usage and, for rate limits,
  optional `retry_after_seconds`. It carries no free text.
- `Usage`: optional input and output token counts. Absent means unknown.
- A provider must stop and clean up when cancelled.
- These types do not validate themselves. The dispatcher is the single point that validates
  what a provider hands back.

### Result
`DispatchResult`: status, output item (success only), usage, retry time, destination id,
vendor, the policy decision and the events.

| Status | Cause |
|---|---|
| `success` | A valid reply within limits |
| `timeout` | The deadline passed, or the provider reported its own timeout |
| `malformed_response` | Reply of the wrong type, empty, not encodable as UTF-8, over the output limit, or any invalid reply or failure metadata |
| `rate_limited` | Reported by the provider |
| `auth_error` | Reported by the provider |
| `unavailable` | Reported by the provider, or no provider is wired for the destination |
| `provider_error` | Any other exception raised by the provider; its message is discarded |

Partial output is never returned. The output item's label is derived from **all** inputs,
including the instruction: highest classification, all domains and categories. The result
records destination and vendor so later phases can trace lineage.

### Returned content and diagnostics
A successful result intentionally carries the draft, as the bytes of its labelled output
item, for the caller to use. Everything diagnostic omits those bytes: the representation and
diagnostic serialization of results, items, requests and replies, as well as events, errors
and decisions.

### Untrusted provider data
Replies, failures and events are checked at runtime, whatever their type hints say. The
dispatcher copies validated values into its own result and keeps no provider object.

| Value | Accepted |
|---|---|
| Reply | Exactly `ProviderReply`, with a `str` text within the output rules |
| Usage | Absent, or exactly `Usage`; each count absent or an integer from 0 to 10^12 (booleans refused) |
| Failure status | `timeout`, `malformed_response`, `rate_limited`, `auth_error`, `unavailable` or `provider_error` |
| Retry time | Absent, or an integer from 1 to 604800 seconds, on `rate_limited` only |
| Event from a provider | Exactly the event type, kind `output`, byte count from 0 to the output limit |

An invalid reply or failure gives `malformed_response` with no output, and usage and retry
time unknown. A check that itself raises counts as invalid. The dispatcher never reads or
chains a provider exception's message. An invalid event is dropped and counted in the
result; it does not change the status, and `emit` never raises into the provider.

Policy denial is not a provider status: it raises `DisclosureDeniedError` with the decision,
as in Phase 0.

### Events
`started` and `finished` are recorded by the dispatcher only. A provider may emit `output`
progress carrying a byte count. Events never carry text. At most 100 are kept per call;
extra ones are dropped, and events emitted after the call ends, including by caller
cancellation, are ignored. Timestamps and
storage come in Phase 3.

## Dispatch order
1. If no provider is wired for the destination, return `unavailable`. Nothing is read or
   spent. An unregistered id is not echoed in the result.
2. Check limits and counts.
3. Load vault files.
4. Check that every item is UTF-8 text and the total size is within limits.
5. Start the deadline.
6. Authorize the instruction and all context together. If denied, raise. Nothing is sent
   and nothing is spent.
7. Prepare the output label, the provider's copies and the event record. Then read the
   clock: if the deadline has passed, return `timeout` without calling the provider. A grant
   spent in step 6 stays spent.
8. Call the provider immediately, with a timer for the time left at that reading and no
   `await` between authorization and the call.
9. Turn the outcome into a result.

Steps 2 to 4 raise an explicit error and spend no grant. Cancellation by the caller
propagates to the provider and to the caller; it is not turned into a result.

A deadline has passed when the clock has reached it, whether or not a cancellation has been
delivered. The clock is injected so that tests are deterministic. If the deadline has passed
when the provider returns or fails, the status is `timeout` and any reply is discarded, even
when the provider swallowed the cancellation and returned normally.

A revocation that arrives after authorization may miss the current hand-off, even though no
`await` separates authorization from the call. It applies from the next check.

### Limits
| Limit | Value |
|---|---|
| Items per request, including the instruction | 32 |
| Total input | 1 MiB |
| Output | default and maximum 1 MiB |
| Timeout | default 120 s, maximum 600 s; must be positive |

## Wiring and vendor identity
- Providers are bound to destination ids by trusted application code. The dispatcher refuses
  at construction a provider bound to an unregistered destination or to Telegram.
- `vendor` names the company or project whose model produces the output, not the CLI. Only
  trusted code declares it; neither configuration nor a provider can. Several destinations may
  share a vendor. A program that picks among several vendors is not registered until Phase 5
  defines how to treat it.
- The application wires **no** providers in Phase 1. Fakes exist only under `tests/`.

## Grants and failed calls
Owner decision, keeping I-004:
- No grant is spent when no provider is wired, or when validation or policy denies the
  request.
- Once Sentinel authorizes the call, a single-use grant is spent, even if the deadline
  passes or the provider times out, rate-limits or fails authentication.
- A later attempt needs a fresh check and, for confidential content, a new grant.
- Phase 1 has no provider availability check before authorization.

## CLI research deliverable
`docs/PROVIDERS.md`, covering Claude Code, Codex and Gemini CLI: non-interactive invocation,
output and event formats, authentication states, rate limit and usage signals, how to disable
tools, user configuration and connectors, session persistence, and terms for automated use of
subscription sign-ins. Sources are official documentation and installed help output, with
date and version. Each statement is marked documented, seen in help output, or unverified.
No model requests, sign-ins or installations. Gemini is not installed, so it is covered from
documentation only. Options that switch models or providers automatically are listed as not
to be used.

## Testing
- **Contract suite:** parametrized over provider factories and scenarios, so a later adapter
  can join it. Covers every status, cancellation, limits and unknown usage.
- **Untrusted data:** malformed text and malformed usage, failure status, retry time and
  events, each with the outcome in the table above.
- **Deadline:** a deadline that passes during authorization prevents the call and leaves the
  grant spent; a late reply is discarded.
- **Labels:** missing classification is treated as RESTRICTED; output carries the highest
  input sensitivity whatever the provider returns.
- **Privacy:** the Phase 0 gateway cases move to the dispatcher or the loader with equal
  assertions: denied content is never passed to a provider; instruction and inline items are
  checked like vault files; one blocked item blocks the call; each identical item needs its
  own grant; revocation applies to the next call; no fallback; errors, events and
  diagnostic representations contain no content, while a successful result returns the
  draft. Telegram cases become wiring refusals; the policy tests for Telegram
  stay.
- **Boundaries:** `forge` imports no subprocess, socket or HTTP module; only the dispatcher
  module calls `Provider.run`. These are source checks, not enforcement.

## Limitations to record
- Python cannot stop trusted code from calling a provider directly or loading vault items and
  using them elsewhere. Moving delivery out of the vault gateway makes the second easier.
- A provider that ignores cancellation and never returns blocks its call. Phase 2 must kill
  processes.
- A revocation after authorization may not stop the current call, and nothing sent can be
  recalled.
- The network guard covers only the test process.
- Fakes show that the contract behaves, not that any real CLI can satisfy or be confined by it.

## Documents to update
DECISIONS.md (new D-015 superseding D-012: the vault gateway reads, the dispatcher delivers),
ARCHITECTURE.md, THREAT_MODEL.md, PROGRESS.md, README.md.

## Acceptance
| PHASES.md criterion | Evidence |
|---|---|
| Same contract suite passes for fakes | Contract suite |
| No live provider calls | No providers wired, no adapters, boundary checks |
| Unavailable provider does not crash the service | Unwired and unavailable-provider tests |

## Left to the builder
Names of internal helpers, where `DisclosureDeniedError` lives, how the dispatcher obtains
destination records from the same registry Sentinel uses, and test file layout.
