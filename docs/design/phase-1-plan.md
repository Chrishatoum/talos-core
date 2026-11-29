# Phase 1 Provider Interface Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** One provider contract and one checked dispatch route, proven with fake providers.

**Architecture:** The vault module becomes a pure reader. `forge/dispatcher.py` gathers labelled content, has Sentinel authorize all of it, calls the provider, and validates everything handed back. Fakes live under `tests/`; the application wires no provider.

**Tech Stack:** Python 3.12+, asyncio, Pydantic, pytest, ruff, strict mypy, uv.

**Spec:** [phase-1-provider-interface.md](phase-1-provider-interface.md). SAFETY.md is normative.

## Global Constraints
- No new dependencies. Async tests call `asyncio.run`.
- No live provider call, sign-in, installation, real adapter or subprocess. Synthetic data only.
- Limits: 32 items including the instruction; 1 MiB total input; output default and maximum 1 MiB; timeout default 120 s, maximum 600 s, positive.
- Provider metadata: token counts absent or `int` 0 to 10^12 (booleans refused); retry time absent or `int` 1 to 604800, on `rate_limited` only; event byte count 0 to the output limit; at most 100 provider events.
- Errors, events, decisions, representations and diagnostic serialization never contain content bytes.
- Commit messages carry no attribution lines. Do not push or merge without the owner's instruction.

Every task ends with this full check, all clean, before its commit:

```sh
uv run --offline --locked pytest -q && uv run --offline --locked ruff check . &&
uv run --offline --locked ruff format --check . && uv run --offline --locked mypy
```

## Review Focus
1. Empty instruction: refused before authorization, no grant spent (Task 3).
2. `timeout_seconds` of NaN or infinity: refused, no grant spent (Task 3).
3. Provider swallows the caller's cancellation and returns: the caller still gets `CancelledError` (Task 5).
4. Two concurrent dispatches and one single-use grant: exactly one provider call (Task 5).
5. Subclass of `ProviderFailure` carrying content in its message: `malformed_response`, message nowhere in the result (Task 4).

## File Structure
| File | Responsibility |
|---|---|
| `src/talos/forge/contract.py` | Types shared with providers. No validation, no logic. |
| `src/talos/forge/validation.py` | Runtime checks of provider-supplied values. |
| `src/talos/forge/dispatcher.py` | Request checks, loading, authorization, call, result. |
| `src/talos/vault/gateway.py` | `VaultReader` only. |
| `src/talos/sentinel/authorizer.py` | Adds `DisclosureDeniedError` and a `registry` property. |
| `tests/fakes/provider.py` | Fake behaviours, scenarios, fake clock. |
| `tests/dispatch_world.py` | Builds a dispatcher over synthetic fixtures. |

---

### Task 1: Contract types and fake provider

**Files:** Create `src/talos/forge/contract.py`, `tests/fakes/provider.py`, `tests/unit/test_contract.py`.

**Interfaces — Produces:**
```python
class ProviderStatus(StrEnum):  # values are the lower-case names
    SUCCESS, TIMEOUT, MALFORMED_RESPONSE, RATE_LIMITED, AUTH_ERROR, UNAVAILABLE, PROVIDER_ERROR
class EventKind(StrEnum): STARTED, OUTPUT, FINISHED
@dataclass(frozen=True)
class ProviderEvent: kind: EventKind; output_bytes: int | None = None
@dataclass(frozen=True)
class Usage: input_tokens: int | None = None; output_tokens: int | None = None
class ProviderRequest(StrictModel):
    instruction: ContentItem; context: tuple[ContentItem, ...]; purpose: Purpose; max_output_bytes: int
class ProviderReply:  # plain class with __slots__, so generic serializers cannot dump it
    def __init__(self, text: str, usage: Usage | None = None) -> None
class ProviderFailure(Exception):
    def __init__(self, status: ProviderStatus, *, usage: Usage | None = None,
                 retry_after_seconds: int | None = None) -> None  # calls super().__init__() with no args
EventSink = Callable[[ProviderEvent], None]
class Provider(Protocol):
    async def run(self, request: ProviderRequest, emit: EventSink) -> ProviderReply: ...
```
Fakes:
```python
Behaviour = Callable[[ProviderRequest, EventSink], Awaitable[object]]
class FakeProvider:  # satisfies Provider; run() records the request, then awaits the behaviour
    def __init__(self, behaviour: Behaviour) -> None
    calls: list[ProviderRequest]; cancelled: bool
def returning(value: object, *events: object) -> Behaviour  # emits each event, returns value
def raising(error: BaseException) -> Behaviour
def hanging() -> Behaviour                                  # waits until cancelled
class FakeClock:  # __call__() -> float, advance(seconds: float) -> None; starts at 0.0
class Scenario(StrEnum): SUCCESS, TIMEOUT, MALFORMED, RATE_LIMITED, AUTH_ERROR, UNAVAILABLE
def scenario_provider(scenario: Scenario) -> FakeProvider
```
`scenario_provider`: success returns `ProviderReply("synthetic draft")`; timeout hangs; malformed returns `"not a reply"`; the rest raise `ProviderFailure` with the matching status.

- [ ] **Step 1: Write the failing tests**
```python
def test_representations_omit_content() -> None:
    secret = item(content=b"CANARY")
    request = ProviderRequest(
        instruction=secret, context=(secret,), purpose=Purpose.EXECUTION, max_output_bytes=10
    )
    reply = ProviderReply("CANARY")
    assert "CANARY" not in repr(request) + request.model_dump_json() + repr(reply) + str(reply)
    assert reply.text == "CANARY"
    assert not dataclasses.is_dataclass(reply) and not hasattr(reply, "__dict__")


def test_failure_has_no_message() -> None:
    failure = ProviderFailure(ProviderStatus.RATE_LIMITED, retry_after_seconds=5)
    assert str(failure) == "" and failure.args == ()
    assert failure.retry_after_seconds == 5 and failure.usage is None


def test_unknown_usage_is_absent() -> None:
    assert Usage() == Usage(input_tokens=None, output_tokens=None)


def test_fake_records_calls() -> None:
    provider = scenario_provider(Scenario.SUCCESS)
    request = ProviderRequest(
        instruction=item(), context=(), purpose=Purpose.EXECUTION, max_output_bytes=100
    )
    reply = asyncio.run(provider.run(request, lambda event: None))
    assert reply.text == "synthetic draft" and provider.calls == [request]
```
- [ ] **Step 2:** `uv run --offline --locked pytest tests/unit/test_contract.py -q` — expect import errors.
- [ ] **Step 3:** Implement both modules to the interfaces above.
- [ ] **Step 4:** Full check — all pass.
- [ ] **Step 5:** `git commit -m "feat: add provider contract and fake providers"`

### Task 2: Vault reader

**Files:** Modify `src/talos/vault/gateway.py`; create `tests/privacy/test_vault_reader.py`.

**Interfaces — Produces:**
```python
class VaultReader:
    def __init__(self, roots: StorageRoots, manifest: Mapping[str, ContentLabel]) -> None
    def load(self, paths: Sequence[str]) -> tuple[ContentItem, ...]
```
`load` takes over the count check (1 to 32), the repeated-path refusal and `_read`. `ContextGateway` delegates to a `VaultReader` until Task 6 removes it.

- [ ] **Step 1: Write failing tests** (reuse `MANIFEST` and `copy_fixtures` from `test_gateway`)
```python
def test_load_returns_labelled_bytes_in_order(layout):
    items = reader(layout).load((CONTACTS, DEADLINES))
    assert [i.label for i in items] == [MANIFEST[CONTACTS], MANIFEST[DEADLINES]]
    assert items[0].content == (layout.vault / CONTACTS).read_bytes()


@pytest.mark.parametrize("paths", [(), (DEADLINES,) * 33, (DEADLINES, DEADLINES)])
def test_load_refuses_bad_batches(layout, paths):
    with pytest.raises(ContextAccessError):
        reader(layout).load(paths)


def test_load_refuses_unlisted_files(layout):
    with pytest.raises(ContextAccessError, match="not listed"):
        reader(layout).load(("university/extra.md",))
```
- [ ] **Step 2:** Run the new file — expect `ImportError` for `VaultReader`.
- [ ] **Step 3:** Implement `VaultReader`; existing gateway tests must stay unchanged and pass.
- [ ] **Step 4:** Full check. **Step 5:** `git commit -m "refactor: separate vault reading from delivery"`

### Task 3: Dispatcher route, request checks and denial

**Files:** Create `src/talos/forge/dispatcher.py`, `tests/dispatch_world.py`, `tests/privacy/test_dispatch.py`; modify `src/talos/errors.py`, `src/talos/sentinel/authorizer.py`, `src/talos/vault/gateway.py` and `tests/privacy/test_gateway.py` (import the moved error and shared fixtures).

**Interfaces — Consumes:** Task 1 types, `VaultReader.load`. **Produces:**
```python
# sentinel/authorizer.py
class DisclosureDeniedError(TalosError)          # moved unchanged from vault/gateway.py
DisclosureAuthorizer.registry -> PolicyRegistry  # read-only property
# errors.py
class DispatchError(TalosError)                  # invalid request or wiring; messages name no content
# forge/dispatcher.py
class DispatchRequest(StrictModel):
    destination_id: str; purpose: Purpose; scope: TaskScope; instruction: ContentItem
    vault_paths: tuple[str, ...] = (); context: tuple[ContentItem, ...] = ()
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS; max_output_bytes: int = MAX_OUTPUT_BYTES
class DispatchResult(StrictModel):
    status: ProviderStatus; destination_id: str | None = None; vendor: str | None = None
    output: ContentItem | None = None; usage: Usage | None = None
    retry_after_seconds: int | None = None; decision: Decision | None = None
    events: tuple[ProviderEvent, ...] = (); dropped_events: int = 0
class Dispatcher:
    def __init__(self, authorizer: DisclosureAuthorizer, vault: VaultReader,
                 providers: Mapping[str, Provider],
                 clock: Callable[[], float] = time.monotonic) -> None
    async def dispatch(self, request: DispatchRequest) -> DispatchResult
# tests/dispatch_world.py  (MANIFEST, paths, ALL_DOMAINS, copy_fixtures move here)
@dataclass
class World: layout: Layout; store: GrantStore; provider: FakeProvider; dispatcher: Dispatcher
def build(layout, behaviour: Behaviour | None = None, *, manifest=MANIFEST,
          clock: Callable[[], float] = time.monotonic,
          policy_clock: Callable[[], datetime] = lambda: NOW) -> World
    # default behaviour returns ProviderReply("synthetic draft"); one provider wired to CLOUD and LOCAL
def make_request(**overrides) -> DispatchRequest   # CLOUD, EXECUTION, ALL_DOMAINS, PUBLIC instruction
def send(world, **overrides) -> DispatchResult     # asyncio.run(dispatch(make_request(...)))
```

- [ ] **Step 1: Write failing tests**
```python
def test_authorized_call_sends_exactly_the_checked_items(world):
    world.store.add(standing())
    inline = item(Classification.PUBLIC, b"inline")
    result = send(world, vault_paths=(DEADLINES,), context=(inline,))
    (sent,) = world.provider.calls
    assert [i.content for i in sent.context] == [
        (world.layout.vault / DEADLINES).read_bytes(),
        b"inline",
    ]
    assert result.status is ProviderStatus.SUCCESS and result.output.content == b"synthetic draft"
    assert (result.destination_id, result.vendor) == (CLOUD.destination_id, CLOUD.vendor)
    assert result.decision.allowed


def test_output_inherits_all_inputs_including_the_instruction(world):
    instruction = item(Classification.CONFIDENTIAL, b"i", ("career",), ("contacts",))
    result = send(
        world,
        destination_id=LOCAL.destination_id,
        instruction=instruction,
        vault_paths=(DEADLINES,),
    )
    assert result.output.label == derive_label([instruction.label, MANIFEST[DEADLINES]])


def test_unlabelled_instruction_is_restricted(world):
    with pytest.raises(DisclosureDeniedError) as caught:
        send(world, instruction=item(None, b"i"))
    assert caught.value.decision.reason is ReasonCode.LOCAL_ONLY and not world.provider.calls


@pytest.mark.parametrize("where", ["instruction", "context", "vault_paths"])
def test_one_blocked_item_blocks_the_call_and_spends_nothing(world, where):
    approved = item(Classification.CONFIDENTIAL, b"ok")
    world.store.add(exact(approved.digest))
    blocked = item(Classification.RESTRICTED, b"no")
    extra = {
        "instruction": {"instruction": blocked},
        "context": {"context": (approved, blocked)},
        "vault_paths": {"context": (approved,), "vault_paths": (BUDGET,)},
    }[where]
    if where == "instruction":
        extra["context"] = (approved,)
    with pytest.raises(DisclosureDeniedError):
        send(world, **extra)
    assert not world.provider.calls and len(world.store.usable()) == 1


@pytest.mark.parametrize("destination", ["unwired-canary", CLOUD_2.destination_id])
def test_unwired_destination_is_unavailable_and_reads_nothing(world, destination):
    world.store.add(standing())
    result = send(world, destination_id=destination, vault_paths=("not/listed.md",))
    assert result.status is ProviderStatus.UNAVAILABLE and result.decision is None
    assert "canary" not in repr(result) and result.events == ()
    assert len(world.store.usable()) == 1


@pytest.mark.parametrize(
    "overrides",
    [
        {"context": (item(),) * 32},
        {"timeout_seconds": 0.0},
        {"timeout_seconds": 601.0},
        {"timeout_seconds": float("nan")},
        {"timeout_seconds": float("inf")},
        {"max_output_bytes": 0},
        {"max_output_bytes": MAX_OUTPUT_BYTES + 1},
        {"instruction": item(content=b"")},
        {"context": (item(content=b"\xff"),)},
        {"context": (item(content=b"x" * MAX_INPUT_BYTES),)},
    ],
)
def test_invalid_request_raises_and_spends_nothing(world, overrides):
    world.store.add(standing())
    with pytest.raises(DispatchError):
        send(world, **overrides)
    assert not world.provider.calls and len(world.store.usable()) == 1


@pytest.mark.parametrize("destination", [TELEGRAM.destination_id, "unregistered"])
def test_wiring_refuses_telegram_and_unregistered(layout, destination):
    with pytest.raises(DispatchError):
        wire(layout, {destination: scenario_provider(Scenario.SUCCESS)})  # helper in dispatch_world


def test_draft_is_returned_but_absent_from_diagnostics(world):
    result = send(world)
    assert "synthetic draft" not in repr(result) + str(result) + result.model_dump_json()
```
Add `wire(layout, providers) -> Dispatcher` to `dispatch_world`; `build` uses it.

- [ ] **Step 2:** Run the new file — expect import errors.
- [ ] **Step 3:** Implement dispatch steps 1 to 6 and 8 and the success result. `destination_id` and `vendor` are set only for registered destinations. Failure handling and the deadline come in Tasks 4 and 5.
- [ ] **Step 4:** Full check. **Step 5:** `git commit -m "feat: dispatch authorized content to providers"`

### Task 4: Outcomes, untrusted provider data and events

**Files:** Create `src/talos/forge/validation.py`, `tests/unit/test_dispatch_outcomes.py`; modify `dispatcher.py`.

**Interfaces — Produces:**
```python
def check_reply(reply: object, max_output_bytes: int) -> tuple[bytes, Usage | None] | None
def check_failure(failure: ProviderFailure) -> tuple[ProviderStatus, Usage | None, int | None] | None
def check_event(event: object, max_output_bytes: int) -> ProviderEvent | None
```
`None` means invalid. Each requires exact types (`type(x) is ...`), returns fresh copies and treats any exception during the check as invalid. Compare `len(text)` with the limit before encoding.

- [ ] **Step 1: Write failing tests**
```python
@pytest.mark.parametrize(
    "reply",
    [
        None,
        "text",
        ProviderReply(""),
        ProviderReply(b"bytes"),
        ProviderReply("\ud800"),
        ProviderReply("x" * 11),
        ProviderReply("é" * 6),
        ProviderReply("ok", usage="many"),
        ProviderReply("ok", Usage(input_tokens=-1)),
        ProviderReply("ok", Usage(output_tokens=True)),
        ProviderReply("ok", Usage(input_tokens=10**12 + 1)),
    ],
)
def test_malformed_reply(layout, reply):
    result = send(build(layout, returning(reply)), max_output_bytes=10)
    assert result.status is ProviderStatus.MALFORMED_RESPONSE
    assert result.output is None and result.usage is None


@pytest.mark.parametrize("status", [s for s in ProviderStatus if s is not ProviderStatus.SUCCESS])
def test_reported_failures_keep_their_status(layout, status):
    result = send(build(layout, raising(ProviderFailure(status))))
    assert result.status is status and result.output is None
    assert result.usage is None and result.retry_after_seconds is None


def test_rate_limit_keeps_valid_metadata(layout):
    failure = ProviderFailure(
        ProviderStatus.RATE_LIMITED, usage=Usage(1, None), retry_after_seconds=604800
    )
    result = send(build(layout, raising(failure)))
    assert result.retry_after_seconds == 604800 and result.usage == Usage(1, None)


@pytest.mark.parametrize(
    "failure",
    [
        ProviderFailure(ProviderStatus.SUCCESS),
        ProviderFailure("timeout"),
        ProviderFailure(ProviderStatus.RATE_LIMITED, retry_after_seconds=0),
        ProviderFailure(ProviderStatus.RATE_LIMITED, retry_after_seconds=604801),
        ProviderFailure(ProviderStatus.RATE_LIMITED, retry_after_seconds=1.5),
        ProviderFailure(ProviderStatus.RATE_LIMITED, retry_after_seconds=True),
        ProviderFailure(ProviderStatus.AUTH_ERROR, retry_after_seconds=5),
        ProviderFailure(ProviderStatus.UNAVAILABLE, usage="many"),
    ],
)
def test_invalid_failure_metadata(layout, failure):
    result = send(build(layout, raising(failure)))
    assert result.status is ProviderStatus.MALFORMED_RESPONSE
    assert result.usage is None and result.retry_after_seconds is None


class Leaky(ProviderFailure):
    def __str__(self) -> str:
        return "CANARY"


@pytest.mark.parametrize(
    ("error", "status"),
    [
        (RuntimeError("CANARY"), ProviderStatus.PROVIDER_ERROR),
        (TimeoutError("CANARY"), ProviderStatus.PROVIDER_ERROR),
        (Leaky(ProviderStatus.AUTH_ERROR), ProviderStatus.MALFORMED_RESPONSE),
    ],
)
def test_exception_text_never_reaches_the_result(layout, error, status, caplog):
    result = send(build(layout, raising(error)))
    assert result.status is status
    assert "CANARY" not in repr(result) + result.model_dump_json() + caplog.text


def test_events_are_validated_bounded_and_wrapped(layout):
    good = ProviderEvent(EventKind.OUTPUT, 3)
    bad = [
        "CANARY",
        ProviderEvent(EventKind.STARTED),
        ProviderEvent(EventKind.FINISHED),
        ProviderEvent(EventKind.OUTPUT),
        ProviderEvent(EventKind.OUTPUT, -1),
        ProviderEvent(EventKind.OUTPUT, True),
        ProviderEvent(EventKind.OUTPUT, "CANARY"),
        ProviderEvent(EventKind.OUTPUT, MAX_OUTPUT_BYTES + 1),
    ]
    result = send(build(layout, returning(ProviderReply("ok"), *bad, *[good] * 101)))
    assert result.status is ProviderStatus.SUCCESS
    assert [e.kind for e in result.events] == [
        EventKind.STARTED,
        *[EventKind.OUTPUT] * 100,
        EventKind.FINISHED,
    ]
    assert result.dropped_events == len(bad) + 1 and "CANARY" not in repr(result)


def test_late_events_are_ignored(layout):
    sinks = []

    async def keep(request, emit):
        sinks.append(emit)
        return ProviderReply("ok")

    result = send(build(layout, keep))
    sinks[0](ProviderEvent(EventKind.OUTPUT, 1))
    assert len(result.events) == 2


def test_failed_call_spends_the_grant_and_retry_needs_a_new_one(layout):
    world = build(layout, raising(ProviderFailure(ProviderStatus.RATE_LIMITED)))
    content = item(Classification.CONFIDENTIAL)
    world.store.add(exact(content.digest))
    assert send(world, context=(content,)).status is ProviderStatus.RATE_LIMITED
    with pytest.raises(DisclosureDeniedError):
        send(world, context=(content,))
    assert len(world.provider.calls) == 1
```
- [ ] **Step 2:** Run the new file — expect failures from unhandled exceptions and missing validation.
- [ ] **Step 3:** Implement the checks and exception handling. Catch `Exception` only; never read `str()` or `args` of a provider exception.
- [ ] **Step 4:** Full check. **Step 5:** `git commit -m "feat: validate provider outcomes and events"`

### Task 5: Deadline, cancellation and revocation

**Files:** Modify `dispatcher.py`; create `tests/unit/test_dispatch_deadline.py`.

**Interfaces — Consumes:** the injected `clock`, `FakeClock`.

Approach: `deadline = clock() + timeout_seconds` before authorization. After authorization compute `remaining = deadline - clock()`; if `<= 0`, return `timeout` with the decision and no events. Wrap the call in `asyncio.timeout(remaining)`, which enters without suspending. Afterwards the deadline has passed if the timeout context expired or `clock() >= deadline`. If the task's `cancelling()` count rose during the call, raise `CancelledError`.

- [ ] **Step 1: Write failing tests**
```python
def test_deadline_passing_during_authorization_prevents_the_call(layout):
    clock = FakeClock()

    def slow_policy_clock():
        clock.advance(10)
        return NOW

    world = build(layout, clock=clock, policy_clock=slow_policy_clock)
    content = item(Classification.CONFIDENTIAL)
    world.store.add(exact(content.digest))
    result = send(world, context=(content,), timeout_seconds=10.0)  # exactly at the deadline
    assert result.status is ProviderStatus.TIMEOUT and result.decision.consumed_grant_ids == ("e1",)
    assert not world.provider.calls and world.store.usable() == () and result.events == ()


def test_hanging_provider_is_cancelled(layout):
    world = build(layout, hanging())
    result = send(world, timeout_seconds=0.01)
    assert result.status is ProviderStatus.TIMEOUT and world.provider.cancelled


@pytest.mark.parametrize(
    "outcome",
    [
        ProviderReply("late"),
        ProviderFailure(ProviderStatus.AUTH_ERROR),
        RuntimeError("late"),
        "malformed",
    ],
)
def test_late_outcome_is_a_timeout(layout, outcome):
    clock = FakeClock()

    async def late(request, emit):
        clock.advance(121)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    result = send(build(layout, late, clock=clock))
    assert result.status is ProviderStatus.TIMEOUT and result.output is None
    assert result.usage is None and result.retry_after_seconds is None


def test_swallowed_deadline_cancellation_is_still_a_timeout(layout):
    async def stubborn(request, emit):
        with contextlib.suppress(asyncio.CancelledError):
            await asyncio.Event().wait()
        return ProviderReply("late")

    result = send(build(layout, stubborn), timeout_seconds=0.01)
    assert result.status is ProviderStatus.TIMEOUT and result.output is None


@pytest.mark.parametrize("swallow", [False, True])
def test_caller_cancellation_propagates(layout, swallow):
    started = asyncio.Event()

    async def behaviour(request, emit):
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            if not swallow:
                raise
        return ProviderReply("ignored")

    world = build(layout, behaviour)

    async def scenario():
        task = asyncio.create_task(world.dispatcher.dispatch(make_request()))
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(scenario())


def test_concurrent_calls_cannot_share_a_single_use_grant(layout):
    world = build(layout)
    content = item(Classification.CONFIDENTIAL)
    world.store.add(exact(content.digest))

    async def both():
        request = make_request(context=(content,))
        return await asyncio.gather(
            *(world.dispatcher.dispatch(request) for _ in range(2)), return_exceptions=True
        )

    outcomes = asyncio.run(both())
    assert sum(isinstance(o, DisclosureDeniedError) for o in outcomes) == 1
    assert len(world.provider.calls) == 1


def test_revocation_after_authorization_applies_to_the_next_call(layout):
    async def revoke_then_reply(request, emit):
        world.store.revoke("s1")
        return ProviderReply("ok")

    world = build(layout, revoke_then_reply)
    world.store.add(standing())
    assert send(world, vault_paths=(DEADLINES,)).status is ProviderStatus.SUCCESS
    with pytest.raises(DisclosureDeniedError):
        send(world, vault_paths=(DEADLINES,))
```
- [ ] **Step 2:** Run the new file with `-k "not hanging and not swallowed and not cancellation"` — expect the deadline cases to fail. The excluded cases cannot finish until the timeout exists.
- [ ] **Step 3:** Implement the approach above.
- [ ] **Step 4:** Full check. **Step 5:** `git commit -m "feat: enforce dispatch deadlines and cancellation"`

### Task 6: Move privacy tests, remove old delivery, add boundary checks

**Files:** Modify `src/talos/vault/gateway.py`, `tests/privacy/test_vault_reader.py`, `tests/privacy/test_dispatch.py`; delete `tests/privacy/test_gateway.py`, `tests/fakes/recipient.py`; create `tests/privacy/test_boundaries.py`.

Move every `test_gateway.py` case; none may be dropped.

| Cases | New home and assertion |
|---|---|
| unsafe files, descriptor leaks, manifest keys and aliases, unlisted file, batch size, repeated path, manifest mutation | `test_vault_reader.py`, through `load`; manifest mutation asserts the original label is returned |
| grants, domains, restricted and unclassified, no fallback, edited file, reviewer authorization, revocation, identical files, no content in denials | `test_dispatch.py`, through `send`; "nothing sent" becomes `not provider.calls` |
| only the named destination receives | `test_dispatch.py` with a distinct provider per destination |
| failed delivery spends the grant | covered by Task 4; keep one case with a `RuntimeError` provider |
| destination without a recipient spends nothing | covered by the unwired test in Task 3 |
| private files to Telegram | wiring refusal in Task 3; `test_policy.py` unchanged |

- [ ] **Step 1: Write the boundary tests** (parse each file under `src/talos` with `ast`)
```python
def test_forge_imports_no_process_or_network_module():
    banned = {"subprocess", "socket", "http", "urllib", "ssl", "multiprocessing"}
    assert imported_roots(SRC / "forge").isdisjoint(banned)
    assert not calls_named(SRC / "forge", prefix="create_subprocess")


def test_only_the_dispatcher_calls_run():
    assert files_calling_attribute(SRC, "run") == {SRC / "forge" / "dispatcher.py"}


def test_vault_cannot_deliver():
    assert not hasattr(gateway, "ContextGateway") and not hasattr(gateway, "Recipient")
```
- [ ] **Step 2:** Run — `test_vault_cannot_deliver` fails.
- [ ] **Step 3:** Move the tests, then delete `ContextGateway`, `Recipient` and the two old files.
- [ ] **Step 4:** Full check. Confirm each row of the table has a test and list any renamed case in the commit body.
- [ ] **Step 5:** `git commit -m "refactor: deliver content only through the dispatcher"`

### Task 7: Shared contract suite

**Files:** Create `tests/contract/__init__.py`, `tests/contract/test_provider_contract.py`.

**Interfaces — Produces:** `ProviderFactory = Callable[[Scenario], Provider]` and `FACTORIES: dict[str, ProviderFactory] = {"fake": scenario_provider}`. A later adapter joins by adding one entry.

- [ ] **Step 1: Write the suite**, parametrized over every factory and scenario, driven through `Dispatcher`:
```python
EXPECTED = {
    Scenario.SUCCESS: ProviderStatus.SUCCESS,
    Scenario.TIMEOUT: ProviderStatus.TIMEOUT,
    Scenario.MALFORMED: ProviderStatus.MALFORMED_RESPONSE,
    Scenario.RATE_LIMITED: ProviderStatus.RATE_LIMITED,
    Scenario.AUTH_ERROR: ProviderStatus.AUTH_ERROR,
    Scenario.UNAVAILABLE: ProviderStatus.UNAVAILABLE,
}


def test_every_scenario_has_an_expectation():
    assert set(EXPECTED) == set(Scenario)


def test_scenario_outcome(layout, factory, scenario):
    result = run_with(layout, factory(scenario), timeout_seconds=0.05)
    assert result.status is EXPECTED[scenario]
    assert (result.output is not None) is (scenario is Scenario.SUCCESS)
    assert result.usage is None and result.retry_after_seconds is None
    assert [e.kind for e in result.events][0] is EventKind.STARTED
    assert result.events[-1].kind is EventKind.FINISHED


def test_service_survives_a_failing_provider(layout, factory):
    # one dispatcher: UNAVAILABLE wired to CLOUD, SUCCESS wired to LOCAL
    assert first.status is ProviderStatus.UNAVAILABLE and second.status is ProviderStatus.SUCCESS
```
`run_with` wires one provider to CLOUD with `wire` and awaits one dispatch.
- [ ] **Step 2:** Run the suite. It should pass; to prove it can fail, temporarily change one `EXPECTED` value, see the failure, restore it.
- [ ] **Step 3:** Full check. **Step 4:** `git commit -m "test: add shared provider contract suite"`

### Task 8: CLI research

**Files:** Create `docs/PROVIDERS.md`.

- [ ] **Step 1:** From an empty scratch directory run only `--version` and `--help` (including subcommand help) for installed `claude` and `codex`. Record versions and date.
- [ ] **Step 2:** Read current official documentation for Claude Code, Codex CLI and Gemini CLI, and each vendor's terms on automated use of subscription sign-ins.
- [ ] **Step 3:** For each CLI cover: non-interactive invocation; output and event formats; authentication states; rate limit and usage signals; disabling tools, user configuration and connectors; session persistence; terms; options never to use (automatic model or provider fallback, permission and sandbox bypass); open questions for Phase 2. Tag every statement `documented` (with URL), `help` (with version) or `unverified`. State that nothing was tested against a model.
- [ ] **Step 4:** Check that every claim has a tag and every `documented` tag a URL that was actually read.
- [ ] **Step 5:** `git commit -m "docs: record official CLI capabilities"`

### Task 9: Documentation and verification

**Files:** Modify `docs/DECISIONS.md`, `docs/ARCHITECTURE.md`, `docs/THREAT_MODEL.md`, `docs/PROGRESS.md`, `README.md`, `src/talos/forge/__init__.py`, `docs/design/phase-1-provider-interface.md` (status).

- [ ] **Step 1:** DECISIONS: D-015 (vault reads, dispatcher delivers; supersedes D-012), D-016 (grant spending on failed calls, as in the design), plus choices made while building, marked awaiting review.
- [ ] **Step 2:** ARCHITECTURE: privacy gateway and implementation status. THREAT_MODEL: replace the gateway revocation bullet; add the design's limitations. README: Phase 1 scope. Docstring: forge now holds the contract and dispatcher.
- [ ] **Step 3:** Run in a fresh clone of the branch in the scratchpad: `uv sync --locked` then the full check. Record actual output.
- [ ] **Step 4:** PROGRESS: changes, test counts, acceptance table from the design, limitations, assumptions, deferred items, approval **pending**.
- [ ] **Step 5:** `git commit -m "docs: record Phase 1 results"`. Report to the owner and stop.
