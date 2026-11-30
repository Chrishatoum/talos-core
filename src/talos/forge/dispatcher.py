"""The only route from labelled content to a provider.

Every item, including the instruction, is authorized together, immediately before the
provider is called. These are checks inside the TALOS process, not isolation: trusted code
could still call a provider directly.
"""

import asyncio
import math
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass

from talos.errors import DispatchError
from talos.forge.capacity import CapacityLimiter
from talos.forge.contract import (
    Provider,
    ProviderEvent,
    ProviderFailure,
    ProviderRequest,
    ProviderStatus,
    Usage,
)
from talos.forge.events import EventRecorder
from talos.forge.validation import check_failure, check_reply
from talos.models import (
    ContentItem,
    Destination,
    DestinationKind,
    DisclosureRequest,
    Purpose,
    StrictModel,
    TaskScope,
    derive_label,
)
from talos.sentinel.authorizer import DisclosureAuthorizer, DisclosureDeniedError
from talos.sentinel.policy import Decision
from talos.vault.gateway import VaultReader

MAX_ITEMS = 32
MAX_INPUT_BYTES = 1024 * 1024
MAX_OUTPUT_BYTES = 1024 * 1024
DEFAULT_TIMEOUT_SECONDS = 120.0
MAX_TIMEOUT_SECONDS = 600.0

_PROVIDER_KINDS = (DestinationKind.LOCAL_PROCESSOR, DestinationKind.CLOUD_PROVIDER)


@dataclass(frozen=True)
class _Outcome:
    """A provider call reduced to validated values."""

    status: ProviderStatus
    content: bytes | None = None
    usage: Usage | None = None
    retry_after_seconds: int | None = None


_MALFORMED = _Outcome(ProviderStatus.MALFORMED_RESPONSE)
_TIMEOUT = _Outcome(ProviderStatus.TIMEOUT)


class DispatchRequest(StrictModel):
    destination_id: str
    purpose: Purpose
    scope: TaskScope
    instruction: ContentItem
    vault_paths: tuple[str, ...] = ()
    context: tuple[ContentItem, ...] = ()
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS
    max_output_bytes: int = MAX_OUTPUT_BYTES


class DispatchResult(StrictModel):
    """Outcome of one dispatch. The draft is in ``output`` and in no diagnostic form."""

    status: ProviderStatus
    destination_id: str | None = None
    """Set only for registered destinations, so caller-supplied text is never echoed."""
    vendor: str | None = None
    output: ContentItem | None = None
    usage: Usage | None = None
    retry_after_seconds: int | None = None
    decision: Decision | None = None
    events: tuple[ProviderEvent, ...] = ()
    dropped_events: int = 0
    destination_held: bool = False
    """Cleanup of a run is unconfirmed, so this destination accepts no more work."""


class Dispatcher:
    """``providers`` is trusted wiring: it binds each destination id to its adapter.

    A provider that manages processes exposes ``capacity`` and ``destination_id``. The
    limiter must be the dispatcher's own and the id the one it is registered under, or a
    hold it places would be ignored or land on another destination.
    """

    def __init__(
        self,
        authorizer: DisclosureAuthorizer,
        vault: VaultReader,
        providers: Mapping[str, Provider],
        clock: Callable[[], float] = time.monotonic,
        capacity: CapacityLimiter | None = None,
    ) -> None:
        capacity = capacity or CapacityLimiter()
        for destination_id, provider in providers.items():
            destination = authorizer.registry.destination(destination_id)
            if destination is None or destination.kind not in _PROVIDER_KINDS:
                raise DispatchError("a provider needs a registered processor destination")
            if getattr(provider, "capacity", capacity) is not capacity:
                raise DispatchError("a provider must share the dispatcher's capacity limiter")
            if hasattr(provider, "capacity") and (
                getattr(provider, "destination_id", None) != destination_id
            ):
                raise DispatchError("a provider must run for the destination it is wired to")
        self._capacity = capacity
        self._authorizer = authorizer
        self._vault = vault
        self._providers = dict(providers)
        self._clock = clock

    async def dispatch(self, request: DispatchRequest) -> DispatchResult:
        """Reserve capacity, then load, check and authorize the content and ask once."""
        destination = self._authorizer.registry.destination(request.destination_id)
        provider = self._providers.get(request.destination_id)
        if destination is None or provider is None:
            return DispatchResult(
                status=ProviderStatus.UNAVAILABLE,
                destination_id=destination.destination_id if destination else None,
                vendor=destination.vendor if destination else None,
            )
        slot = self._capacity.try_reserve(destination.destination_id)
        if slot is None:
            # Nothing has been read, authorized or spent.
            return DispatchResult(
                status=ProviderStatus.BUSY,
                destination_id=destination.destination_id,
                vendor=destination.vendor,
                destination_held=self._capacity.is_held(destination.destination_id),
            )
        try:
            return await self._dispatch(request, destination, provider)
        finally:
            slot.close()  # a held run keeps its place in the limiter

    async def _dispatch(
        self, request: DispatchRequest, destination: Destination, provider: Provider
    ) -> DispatchResult:
        context = self._gather(request)
        items = (request.instruction, *context)
        deadline = self._clock() + request.timeout_seconds
        # No suspension point from here to the provider call. A revocation from another
        # thread can still miss this hand-off; it applies from the next check.
        decision = self._authorizer.authorize(
            DisclosureRequest(
                items=items,
                destination_id=destination.destination_id,
                purpose=request.purpose,
                scope=request.scope,
            )
        )
        if not decision.allowed:
            raise DisclosureDeniedError(decision)
        # The draft's label is fixed before the call, and the provider receives copies,
        # so nothing it does to them can lower a label.
        output_label = derive_label([item.label for item in items])
        recorder = EventRecorder(request.max_output_bytes)
        provider_request = ProviderRequest(
            instruction=request.instruction.model_copy(deep=True),
            context=tuple(item.model_copy(deep=True) for item in context),
            purpose=request.purpose,
            max_output_bytes=request.max_output_bytes,
        )
        try:
            outcome = await self._call(provider, provider_request, recorder, deadline)
        finally:
            events = recorder.finish()  # also when cancellation propagates
        if outcome is None:
            # Too late to call. A grant spent above stays spent.
            return DispatchResult(
                status=ProviderStatus.TIMEOUT,
                destination_id=destination.destination_id,
                vendor=destination.vendor,
                decision=decision,
                destination_held=self._capacity.is_held(destination.destination_id),
            )
        output = None
        if outcome.content is not None:
            output = ContentItem(label=output_label, content=outcome.content)
        return DispatchResult(
            status=outcome.status,
            destination_id=destination.destination_id,
            vendor=destination.vendor,
            output=output,
            usage=outcome.usage,
            retry_after_seconds=outcome.retry_after_seconds,
            decision=decision,
            events=events,
            dropped_events=recorder.dropped,
            destination_held=self._capacity.is_held(destination.destination_id),
        )

    async def _call(
        self,
        provider: Provider,
        request: ProviderRequest,
        recorder: EventRecorder,
        deadline: float,
    ) -> _Outcome | None:
        """Ask once, or return None without asking if the deadline has passed.

        A reply or failure that arrives after the deadline is discarded.
        """
        task = asyncio.current_task()
        assert task is not None  # noqa: S101 - a coroutine always runs inside a task
        cancellations = task.cancelling()
        outcome = _TIMEOUT
        # Read the clock last: all preparation is done, and only the timer precedes the call.
        remaining = deadline - self._clock()
        if remaining <= 0:
            return None
        timer = asyncio.timeout(remaining)
        try:
            async with timer:
                outcome = await _ask(provider, request, recorder)
        except TimeoutError:
            pass  # raised by the timer; provider errors are already outcomes
        except asyncio.CancelledError:
            if task.cancelling():
                raise
            outcome = _Outcome(ProviderStatus.PROVIDER_ERROR)  # the provider's own
        # A provider that swallows the caller's cancellation must not hide it.
        if task.cancelling() > cancellations:
            raise asyncio.CancelledError
        if timer.expired() or self._clock() >= deadline:
            return _TIMEOUT
        return outcome

    def _gather(self, request: DispatchRequest) -> tuple[ContentItem, ...]:
        """Check the request and return its context. Nothing is authorized or spent here."""
        if 1 + len(request.vault_paths) + len(request.context) > MAX_ITEMS:
            raise DispatchError(f"a request may hold at most {MAX_ITEMS} items")
        timeout = request.timeout_seconds
        if not (math.isfinite(timeout) and 0 < timeout <= MAX_TIMEOUT_SECONDS):
            raise DispatchError("timeout must be positive and within the limit")
        if not 0 < request.max_output_bytes <= MAX_OUTPUT_BYTES:
            raise DispatchError("output limit must be positive and within the limit")
        if not request.instruction.content:
            raise DispatchError("the instruction must not be empty")
        loaded = self._vault.load(request.vault_paths) if request.vault_paths else ()
        context = (*loaded, *request.context)
        items = (request.instruction, *context)
        if sum(len(item.content) for item in items) > MAX_INPUT_BYTES:
            raise DispatchError("total input is too large")
        for item in items:
            try:
                item.content.decode("utf-8")
            except UnicodeDecodeError:
                # Suppress the cause: it quotes the bytes.
                raise DispatchError("every item must be UTF-8 text") from None
        return context


async def _ask(provider: Provider, request: ProviderRequest, recorder: EventRecorder) -> _Outcome:
    """Reduce one call to an outcome. Exception messages are never read, logged or chained."""
    try:
        reply = await provider.run(request, recorder.emit)
    except ProviderFailure as failure:
        checked = check_failure(failure)
        if checked is None:
            return _MALFORMED
        status, usage, retry = checked
        return _Outcome(status, usage=usage, retry_after_seconds=retry)
    except Exception:
        return _Outcome(ProviderStatus.PROVIDER_ERROR)
    answer = check_reply(reply, request.max_output_bytes)
    if answer is None:
        return _MALFORMED
    content, usage = answer
    return _Outcome(ProviderStatus.SUCCESS, content=content, usage=usage)
