"""Whatever a provider hands back is untrusted, and every outcome is a typed result."""

import pytest

from talos.forge.contract import (
    EventKind,
    EventSink,
    ProviderEvent,
    ProviderFailure,
    ProviderReply,
    ProviderRequest,
    ProviderStatus,
    Usage,
)
from talos.forge.dispatcher import MAX_OUTPUT_BYTES
from talos.models import Classification
from talos.sentinel.authorizer import DisclosureDeniedError
from tests.builders import exact, item
from tests.dispatch_world import build, send
from tests.fakes.provider import raising, returning
from tests.layout import Layout


@pytest.mark.parametrize(
    "reply",
    [
        None,
        "text",
        ProviderReply(""),
        ProviderReply(b"bytes"),  # type: ignore[arg-type]
        ProviderReply("\ud800"),
        ProviderReply("x" * 11),
        ProviderReply("é" * 6),
        ProviderReply("ok", usage="many"),  # type: ignore[arg-type]
        ProviderReply("ok", Usage(input_tokens=-1)),
        ProviderReply("ok", Usage(output_tokens=True)),
        ProviderReply("ok", Usage(input_tokens=10**12 + 1)),
    ],
    ids=[
        "none",
        "str",
        "empty",
        "bytes",
        "surrogate",
        "long",
        "long-encoded",
        "usage-type",
        "negative",
        "boolean",
        "huge",
    ],
)
def test_malformed_reply(layout: Layout, reply: object) -> None:
    result = send(build(layout, returning(reply)), max_output_bytes=10)
    assert result.status is ProviderStatus.MALFORMED_RESPONSE
    assert result.output is None
    assert result.usage is None


def test_valid_usage_is_reported_and_missing_counts_stay_unknown(layout: Layout) -> None:
    reply = ProviderReply("ok", Usage(input_tokens=10**12))
    result = send(build(layout, returning(reply)))
    assert result.usage == Usage(10**12, None)
    assert result.usage is not reply.usage


def test_provider_cannot_report_busy(layout: Layout) -> None:
    result = send(build(layout, raising(ProviderFailure(ProviderStatus.BUSY))))
    assert result.status is ProviderStatus.MALFORMED_RESPONSE


NOT_REPORTABLE = (ProviderStatus.SUCCESS, ProviderStatus.BUSY)


@pytest.mark.parametrize("status", [s for s in ProviderStatus if s not in NOT_REPORTABLE])
def test_reported_failures_keep_their_status(layout: Layout, status: ProviderStatus) -> None:
    result = send(build(layout, raising(ProviderFailure(status))))
    assert result.status is status
    assert result.output is None
    assert result.usage is None
    assert result.retry_after_seconds is None


def test_rate_limit_keeps_valid_metadata(layout: Layout) -> None:
    failure = ProviderFailure(
        ProviderStatus.RATE_LIMITED, usage=Usage(1, None), retry_after_seconds=604800
    )
    result = send(build(layout, raising(failure)))
    assert result.retry_after_seconds == 604800
    assert result.usage == Usage(1, None)


@pytest.mark.parametrize(
    "failure",
    [
        ProviderFailure(ProviderStatus.SUCCESS),
        ProviderFailure("timeout"),  # type: ignore[arg-type]
        ProviderFailure(ProviderStatus.RATE_LIMITED, retry_after_seconds=0),
        ProviderFailure(ProviderStatus.RATE_LIMITED, retry_after_seconds=604801),
        ProviderFailure(ProviderStatus.RATE_LIMITED, retry_after_seconds=1.5),  # type: ignore[arg-type]
        ProviderFailure(ProviderStatus.RATE_LIMITED, retry_after_seconds=True),
        ProviderFailure(ProviderStatus.AUTH_ERROR, retry_after_seconds=5),
        ProviderFailure(ProviderStatus.UNAVAILABLE, usage="many"),  # type: ignore[arg-type]
    ],
    ids=["success", "string", "zero", "late", "float", "boolean", "not-limited", "usage"],
)
def test_invalid_failure_metadata(layout: Layout, failure: ProviderFailure) -> None:
    result = send(build(layout, raising(failure)))
    assert result.status is ProviderStatus.MALFORMED_RESPONSE
    assert result.usage is None
    assert result.retry_after_seconds is None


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
    ids=["runtime", "timeout", "subclass"],
)
def test_exception_text_never_reaches_the_result(
    layout: Layout,
    error: Exception,
    status: ProviderStatus,
    caplog: pytest.LogCaptureFixture,
) -> None:
    result = send(build(layout, raising(error)))
    assert result.status is status
    assert "CANARY" not in repr(result) + result.model_dump_json() + caplog.text


def test_events_are_validated_bounded_and_wrapped(layout: Layout) -> None:
    good = ProviderEvent(EventKind.OUTPUT, 3)
    bad: list[object] = [
        "CANARY",
        ProviderEvent(EventKind.STARTED),
        ProviderEvent(EventKind.FINISHED),
        ProviderEvent(EventKind.OUTPUT),
        ProviderEvent(EventKind.OUTPUT, -1),
        ProviderEvent(EventKind.OUTPUT, True),
        ProviderEvent(EventKind.OUTPUT, "CANARY"),  # type: ignore[arg-type]
        ProviderEvent(EventKind.OUTPUT, MAX_OUTPUT_BYTES + 1),
    ]
    behaviour = returning(ProviderReply("ok"), *bad, *[good] * 101)
    result = send(build(layout, behaviour))
    assert result.status is ProviderStatus.SUCCESS
    assert [e.kind for e in result.events] == [
        EventKind.STARTED,
        *[EventKind.OUTPUT] * 100,
        EventKind.FINISHED,
    ]
    assert result.dropped_events == len(bad) + 1
    assert "CANARY" not in repr(result)


def test_failures_are_also_wrapped_in_events(layout: Layout) -> None:
    result = send(build(layout, raising(ProviderFailure(ProviderStatus.UNAVAILABLE))))
    assert [e.kind for e in result.events] == [EventKind.STARTED, EventKind.FINISHED]


def test_late_events_are_ignored(layout: Layout) -> None:
    sinks: list[EventSink] = []

    async def keep(request: ProviderRequest, emit: EventSink) -> object:
        sinks.append(emit)
        return ProviderReply("ok")

    result = send(build(layout, keep))
    sinks[0](ProviderEvent(EventKind.OUTPUT, 1))
    assert len(result.events) == 2
    assert result.dropped_events == 0


def test_failed_call_spends_the_grant_and_retry_needs_a_new_one(layout: Layout) -> None:
    world = build(layout, raising(ProviderFailure(ProviderStatus.RATE_LIMITED)))
    content = item(Classification.CONFIDENTIAL)
    world.store.add(exact(content.digest))
    assert send(world, context=(content,)).status is ProviderStatus.RATE_LIMITED
    with pytest.raises(DisclosureDeniedError):
        send(world, context=(content,))
    assert len(world.provider.calls) == 1
