import asyncio
import dataclasses

from talos.forge.contract import (
    ProviderFailure,
    ProviderReply,
    ProviderRequest,
    ProviderStatus,
    Usage,
)
from talos.models import Purpose
from tests.builders import item
from tests.fakes.provider import Scenario, scenario_provider


def test_representations_omit_content() -> None:
    secret = item(content=b"CANARY")
    request = ProviderRequest(
        instruction=secret, context=(secret,), purpose=Purpose.EXECUTION, max_output_bytes=10
    )
    reply = ProviderReply("CANARY")
    shown = repr(request) + request.model_dump_json() + repr(reply) + str(reply)
    assert "CANARY" not in shown
    assert reply.text == "CANARY"
    assert not dataclasses.is_dataclass(reply)
    assert not hasattr(reply, "__dict__")


def test_failure_has_no_message() -> None:
    failure = ProviderFailure(ProviderStatus.RATE_LIMITED, retry_after_seconds=5)
    assert str(failure) == ""
    assert failure.args == ()
    assert failure.retry_after_seconds == 5
    assert failure.usage is None


def test_unknown_usage_is_absent() -> None:
    assert Usage() == Usage(input_tokens=None, output_tokens=None)


def test_fake_records_calls() -> None:
    provider = scenario_provider(Scenario.SUCCESS)
    request = ProviderRequest(
        instruction=item(), context=(), purpose=Purpose.EXECUTION, max_output_bytes=100
    )
    reply = asyncio.run(provider.run(request, lambda event: None))
    assert reply.text == "synthetic draft"
    assert provider.calls == [request]
