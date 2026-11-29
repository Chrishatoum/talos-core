"""The only route from labelled content to a provider.

Every item, including the instruction, is authorized together, immediately before the
provider is called. These are checks inside the TALOS process, not isolation: trusted code
could still call a provider directly.
"""

import math
import time
from collections.abc import Callable, Mapping

from talos.errors import DispatchError
from talos.forge.contract import (
    Provider,
    ProviderEvent,
    ProviderRequest,
    ProviderStatus,
    Usage,
)
from talos.models import (
    ContentItem,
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


class Dispatcher:
    """``providers`` is trusted wiring: it binds each destination id to its adapter."""

    def __init__(
        self,
        authorizer: DisclosureAuthorizer,
        vault: VaultReader,
        providers: Mapping[str, Provider],
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        for destination_id in providers:
            destination = authorizer.registry.destination(destination_id)
            if destination is None or destination.kind not in _PROVIDER_KINDS:
                raise DispatchError("a provider needs a registered processor destination")
        self._authorizer = authorizer
        self._vault = vault
        self._providers = dict(providers)
        self._clock = clock

    async def dispatch(self, request: DispatchRequest) -> DispatchResult:
        """Load, check and authorize the content, then ask the provider once."""
        destination = self._authorizer.registry.destination(request.destination_id)
        provider = self._providers.get(request.destination_id)
        if destination is None or provider is None:
            return DispatchResult(
                status=ProviderStatus.UNAVAILABLE,
                destination_id=destination.destination_id if destination else None,
                vendor=destination.vendor if destination else None,
            )
        context = self._gather(request)
        items = (request.instruction, *context)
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
        reply = await provider.run(
            ProviderRequest(
                instruction=request.instruction,
                context=context,
                purpose=request.purpose,
                max_output_bytes=request.max_output_bytes,
            ),
            lambda event: None,
        )
        return DispatchResult(
            status=ProviderStatus.SUCCESS,
            destination_id=destination.destination_id,
            vendor=destination.vendor,
            output=ContentItem(
                label=derive_label([item.label for item in items]),
                content=reply.text.encode(),
            ),
            decision=decision,
        )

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
