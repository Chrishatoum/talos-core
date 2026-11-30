"""The provider contract over the executor. Real runs use only the fake program."""

import asyncio
import json
import logging
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

import pytest

from talos.errors import DispatchError
from talos.forge import protocol
from talos.forge.contract import (
    EventKind,
    ProviderEvent,
    ProviderFailure,
    ProviderReply,
    ProviderRequest,
    ProviderStatus,
)
from talos.forge.executor import Execution, Executor
from talos.forge.protocol import Ending, Message, Start
from talos.forge.subprocess_provider import SubprocessProvider, build_providers, encode_request
from talos.models import Classification, Purpose
from tests.builders import item
from tests.dispatch_world import make_request, wire
from tests.execution_world import DESTINATION, ExecutionWorld
from tests.layout import Layout
from tests.process_world import fake_spec, recorded, remove

REQUEST = ProviderRequest(
    instruction=item(Classification.PUBLIC, b"synthetic instruction"),
    context=(item(Classification.INTERNAL, "synthetic context é".encode()),),
    purpose=Purpose.EXECUTION,
    max_output_bytes=1000,
)


class Scripted:
    """Stands in for the executor so that every outcome can be produced exactly."""

    def __init__(self, execution: Execution, chunks: tuple[int, ...] = ()) -> None:
        self.execution = execution
        self.chunks = chunks
        self.calls: list[tuple[Any, ...]] = []

    async def execute(
        self, spec: object, stdin: bytes, limit: int, on_output: Callable[[int], None]
    ) -> Execution:
        self.calls.append((spec, stdin, limit))
        for size in self.chunks:
            on_output(size)
        return self.execution


def ran(
    ending: Ending | None = Ending.EXITED,
    exit_code: int | None = 0,
    output: bytes = b"synthetic draft",
    *,
    exceeded: bool = False,
    confirmed: bool = True,
) -> Execution:
    return Execution(
        ending, exit_code, output, output_exceeded=exceeded, cleanup_confirmed=confirmed
    )


def provider_for(scripted: Scripted, tmp_path: Path) -> SubprocessProvider:
    return SubprocessProvider(fake_spec("reply", tmp_path), cast(Executor, scripted))


def ask(
    scripted: Scripted, tmp_path: Path, events: list[ProviderEvent] | None = None
) -> ProviderReply:
    sink = (events if events is not None else []).append
    return asyncio.run(provider_for(scripted, tmp_path).run(REQUEST, sink))


def test_successful_exit_is_a_reply(tmp_path: Path) -> None:
    scripted = Scripted(ran())
    reply = ask(scripted, tmp_path)
    assert reply.text == "synthetic draft"
    assert reply.usage is None
    ((_, stdin, limit),) = scripted.calls
    assert stdin == encode_request(REQUEST)
    assert limit == 1000


@pytest.mark.parametrize(
    ("execution", "status"),
    [
        (ran(confirmed=False), ProviderStatus.PROVIDER_ERROR),
        (ran(exceeded=True, confirmed=False), ProviderStatus.PROVIDER_ERROR),
        (ran(Ending.STOPPED, None, b"", exceeded=True), ProviderStatus.MALFORMED_RESPONSE),
        (ran(exceeded=True), ProviderStatus.MALFORMED_RESPONSE),
        (ran(Ending.START_FAILED, None, b""), ProviderStatus.UNAVAILABLE),
        (ran(Ending.NOT_STARTED, None, b""), ProviderStatus.UNAVAILABLE),
        (ran(output=b"\xff"), ProviderStatus.MALFORMED_RESPONSE),
        (ran(exit_code=3), ProviderStatus.RATE_LIMITED),
        (ran(exit_code=4), ProviderStatus.AUTH_ERROR),
        (ran(exit_code=5), ProviderStatus.UNAVAILABLE),
        (ran(exit_code=9), ProviderStatus.PROVIDER_ERROR),
        (ran(Ending.SIGNALED, None), ProviderStatus.PROVIDER_ERROR),
        (ran(Ending.STOPPED, 0), ProviderStatus.PROVIDER_ERROR),
        (ran(None, None, b""), ProviderStatus.PROVIDER_ERROR),
    ],
)
def test_other_outcomes_are_failures(
    tmp_path: Path, execution: Execution, status: ProviderStatus
) -> None:
    with pytest.raises(ProviderFailure) as caught:
        ask(Scripted(execution), tmp_path)
    assert caught.value.status is status
    assert caught.value.usage is None
    assert caught.value.retry_after_seconds is None


def test_output_events_carry_only_counts(tmp_path: Path) -> None:
    events: list[ProviderEvent] = []
    ask(Scripted(ran(), chunks=(10, 5)), tmp_path, events)
    assert events == [
        ProviderEvent(EventKind.OUTPUT, 10),
        ProviderEvent(EventKind.OUTPUT, 5),
    ]


def test_input_has_no_labels() -> None:
    assert json.loads(encode_request(REQUEST)) == {
        "instruction": "synthetic instruction",
        "context": ["synthetic context é"],
    }


def test_duplicate_destination_is_refused(execution: ExecutionWorld) -> None:
    spec = fake_spec("reply", execution.pid_dir)
    with pytest.raises(DispatchError):
        build_providers([spec, spec], execution.executor())


def test_providers_are_keyed_by_their_destination(execution: ExecutionWorld) -> None:
    executor = execution.executor()
    providers = build_providers([fake_spec("reply", execution.pid_dir)], executor)
    assert list(providers) == [DESTINATION]
    provider = providers[DESTINATION]
    assert isinstance(provider, SubprocessProvider)
    assert provider.capacity is execution.capacity
    assert provider.destination_id == DESTINATION


def test_miswired_command_is_refused(layout: Layout, execution: ExecutionWorld) -> None:
    spec = fake_spec("reply", execution.pid_dir, destination_id="synthetic-other")
    provider = SubprocessProvider(spec, execution.executor())
    with pytest.raises(DispatchError):
        wire(layout, {DESTINATION: provider}, capacity=execution.capacity)


def dispatched(layout: Layout, execution: ExecutionWorld, mode: str, **overrides: Any) -> Any:
    providers = build_providers([fake_spec(mode, execution.pid_dir)], execution.executor())
    dispatcher = wire(layout, providers, capacity=execution.capacity)
    return asyncio.run(dispatcher.dispatch(make_request(**overrides)))


def test_end_to_end_echo(layout: Layout, execution: ExecutionWorld) -> None:
    result = dispatched(layout, execution, "echo-input")
    assert result.status is ProviderStatus.SUCCESS
    assert result.output is not None
    assert json.loads(result.output.content)["instruction"] == "synthetic instruction"
    assert not result.destination_held


def test_deadline_cleans_up(layout: Layout, execution: ExecutionWorld) -> None:
    result = dispatched(layout, execution, "hang", timeout_seconds=1.0)
    assert result.status is ProviderStatus.TIMEOUT
    assert not result.destination_held
    execution.assert_released()


def test_deadline_during_startup(layout: Layout, execution: ExecutionWorld) -> None:
    result = dispatched(layout, execution, "hang", timeout_seconds=0.001)
    assert result.status is ProviderStatus.TIMEOUT
    execution.assert_released()


def test_unconfirmed_cleanup_is_visible(layout: Layout, execution: ExecutionWorld) -> None:
    result = dispatched(layout, execution, "escape-holding-pipe")
    try:
        assert result.status is ProviderStatus.PROVIDER_ERROR
        assert result.destination_held
        assert result.output is None
    finally:
        for escapee in recorded(execution.pid_dir, "escapee"):
            remove(escapee)


def test_no_request_data_in_command(
    layout: Layout, execution: ExecutionWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent: list[Message] = []
    real = protocol.encode

    def record(message: Message) -> bytes:
        sent.append(message)
        return real(message)

    monkeypatch.setattr("talos.forge.executor.encode", record)
    dispatched(
        layout,
        execution,
        "reply",
        instruction=item(Classification.PUBLIC, b"marker-instruction"),
        context=(item(Classification.PUBLIC, b"marker-context"),),
    )
    starts = [message for message in sent if isinstance(message, Start)]
    assert starts
    assert "marker-" not in repr(starts)


def test_environment_marker_in_talos_is_not_inherited(
    layout: Layout, execution: ExecutionWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TALOS_SYNTHETIC_MARKER", "marker")
    result = dispatched(layout, execution, "report")
    assert result.output is not None
    assert b"TALOS_SYNTHETIC_MARKER" not in result.output.content


def test_markers_absent_from_records_results_and_logs(
    layout: Layout, execution: ExecutionWorld, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    result = dispatched(
        layout,
        execution,
        "escape-holding-pipe",  # leaves a record behind to inspect
        instruction=item(Classification.PUBLIC, b"marker-instruction"),
    )
    try:
        stored = "".join(
            path.read_text() for path in (execution.state / "runs").iterdir() if path.is_file()
        )
        assert '"destination_id"' in stored
        for text in (stored, repr(result), result.model_dump_json(), caplog.text):
            assert "marker-" not in text
            assert "synthetic draft" not in text
    finally:
        for escapee in recorded(execution.pid_dir, "escapee"):
            remove(escapee)
