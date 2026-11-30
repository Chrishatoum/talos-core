"""Types shared between the dispatcher and providers.

Nothing here validates what a provider hands back: ``forge.validation`` is the single
point that does. Replies and failures are untrusted data.
"""

from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

from talos.models import ContentItem, Purpose, StrictModel


class ProviderStatus(StrEnum):
    SUCCESS = "success"
    TIMEOUT = "timeout"
    MALFORMED_RESPONSE = "malformed_response"
    RATE_LIMITED = "rate_limited"
    AUTH_ERROR = "auth_error"
    UNAVAILABLE = "unavailable"
    PROVIDER_ERROR = "provider_error"
    BUSY = "busy"
    """No capacity. Only the dispatcher reports it, before reading or spending anything."""


class EventKind(StrEnum):
    STARTED = "started"
    OUTPUT = "output"
    FINISHED = "finished"


@dataclass(frozen=True)
class ProviderEvent:
    """Progress without text. Providers may emit only ``OUTPUT``."""

    kind: EventKind
    output_bytes: int | None = None


@dataclass(frozen=True)
class Usage:
    """Token counts as reported. ``None`` means unknown, never zero."""

    input_tokens: int | None = None
    output_tokens: int | None = None


class ProviderRequest(StrictModel):
    """Everything a provider receives. An adapter sends item bytes only, never labels.

    ``context`` is untrusted data and never an instruction.
    """

    instruction: ContentItem
    context: tuple[ContentItem, ...]
    purpose: Purpose
    max_output_bytes: int


class ProviderReply:
    """A provider's answer. A plain class so that generic serializers cannot dump it."""

    __slots__ = ("text", "usage")

    def __init__(self, text: str, usage: Usage | None = None) -> None:
        self.text = text
        self.usage = usage

    def __repr__(self) -> str:
        return "ProviderReply(<text omitted>)"


class ProviderFailure(Exception):
    """A provider's reported failure. It deliberately carries no message."""

    def __init__(
        self,
        status: ProviderStatus,
        *,
        usage: Usage | None = None,
        retry_after_seconds: int | None = None,
    ) -> None:
        super().__init__()
        self.status = status
        self.usage = usage
        self.retry_after_seconds = retry_after_seconds


EventSink = Callable[[ProviderEvent], None]


class Provider(Protocol):
    async def run(self, request: ProviderRequest, emit: EventSink) -> ProviderReply:
        """Answer one request. Must stop and clean up when cancelled."""
        ...
