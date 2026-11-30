"""Runtime checks of everything a provider hands back, whatever its type hints say.

Each function returns fresh values, or ``None`` when the input is invalid. Exact type
checks refuse subclasses, and a check that raises counts as invalid.
"""

from talos.forge.contract import (
    EventKind,
    ProviderEvent,
    ProviderFailure,
    ProviderReply,
    ProviderStatus,
    Usage,
)

MAX_TOKENS = 10**12
MAX_RETRY_AFTER_SECONDS = 7 * 24 * 60 * 60
_NOT_REPORTABLE = (ProviderStatus.SUCCESS, ProviderStatus.BUSY)


def check_reply(reply: object, max_output_bytes: int) -> tuple[bytes, Usage | None] | None:
    try:
        if type(reply) is not ProviderReply:
            return None
        text = reply.text
        # The character count is a cheap lower bound, checked before encoding.
        if type(text) is not str or not 0 < len(text) <= max_output_bytes:
            return None
        content = text.encode("utf-8")
        if len(content) > max_output_bytes:
            return None
        return content, _copy_usage(reply.usage)
    except Exception:
        return None


def check_failure(
    failure: ProviderFailure,
) -> tuple[ProviderStatus, Usage | None, int | None] | None:
    try:
        if type(failure) is not ProviderFailure:
            return None
        status = failure.status
        if type(status) is not ProviderStatus or status in _NOT_REPORTABLE:
            return None
        retry = failure.retry_after_seconds
        if retry is not None and not (
            status is ProviderStatus.RATE_LIMITED
            and type(retry) is int
            and 1 <= retry <= MAX_RETRY_AFTER_SECONDS
        ):
            return None
        return status, _copy_usage(failure.usage), retry
    except Exception:
        return None


def check_event(event: object, max_output_bytes: int) -> ProviderEvent | None:
    """Providers may report only output progress."""
    try:
        if type(event) is not ProviderEvent or event.kind is not EventKind.OUTPUT:
            return None
        size = event.output_bytes
        if type(size) is not int or not 0 <= size <= max_output_bytes:
            return None
        return ProviderEvent(EventKind.OUTPUT, size)
    except Exception:
        return None


def _copy_usage(usage: object) -> Usage | None:
    """Raise ``ValueError`` for anything but absent or well-formed usage."""
    if usage is None:
        return None
    if type(usage) is not Usage:
        raise ValueError("invalid usage")
    counts = (usage.input_tokens, usage.output_tokens)
    if not all(c is None or (type(c) is int and 0 <= c <= MAX_TOKENS) for c in counts):
        raise ValueError("invalid usage")
    return Usage(*counts)
