"""Synthetic Telegram command, allowlist and restart-deduplication tests."""

from collections.abc import Iterator
from pathlib import Path

import pytest

from talos.command.telegram import FakeTelegramTransport, TelegramInterface, TelegramUpdate
from talos.config import TelegramConfig
from talos.errors import ConflictError
from talos.gate.workspace import Workspace
from talos.memory.recovery import open_memory
from talos.service import ApplicationService


@pytest.fixture
def interface(tmp_path: Path) -> Iterator[TelegramInterface]:
    state = tmp_path / "state"
    state.mkdir(mode=0o700)
    memory = open_memory(state)
    transport = FakeTelegramTransport()
    yield TelegramInterface(
        memory.database,
        transport,
        memory.records._clock,
        frozenset({123}),
        frozenset({456}),
    )
    memory.close()


def test_allowlists_reject_user_and_chat(interface: TelegramInterface) -> None:
    with pytest.raises(ConflictError):
        interface.handle(TelegramUpdate(1, 999, 456, "message", text="/status"))
    with pytest.raises(ConflictError):
        interface.handle(TelegramUpdate(2, 123, 999, "message", text="/status"))


@pytest.mark.parametrize(
    ("text", "response"),
    [
        (" /status ", "TALOS status"),
        ("/status@example-bot", "TALOS status"),
        ("/help", "Commands"),
        ("/tasks", "Tasks"),
        ("/limits", "Limits"),
        ("/approvals", "Approvals"),
    ],
)
def test_fixed_status_commands(interface: TelegramInterface, text: str, response: str) -> None:
    transport = interface._transport
    assert isinstance(transport, FakeTelegramTransport)
    assert interface.handle(TelegramUpdate(10, 123, 456, "message", text=text)) == "handled"
    assert response in transport.messages[-1][1]


def test_duplicate_update_is_recorded_once(interface: TelegramInterface, tmp_path: Path) -> None:
    update = TelegramUpdate(20, 123, 456, "message", text="/status")
    assert interface.handle(update) == "handled"
    assert interface.handle(update) == "duplicate"


def test_duplicate_update_survives_restart(tmp_path: Path) -> None:
    state = tmp_path / "state"
    state.mkdir(mode=0o700)
    first = open_memory(state)
    transport = FakeTelegramTransport()
    first_interface = TelegramInterface(
        first.database,
        transport,
        first.records._clock,
        frozenset({123}),
        frozenset({456}),
    )
    update = TelegramUpdate(21, 123, 456, "message", text="/status")
    assert first_interface.handle(update) == "handled"
    first.close()

    reopened = open_memory(state)
    try:
        reopened_interface = TelegramInterface(
            reopened.database,
            transport,
            reopened.records._clock,
            frozenset({123}),
            frozenset({456}),
        )
        assert reopened_interface.handle(update) == "duplicate"
        assert len(transport.messages) == 1
    finally:
        reopened.close()


def test_synthetic_task_uses_application_service(tmp_path: Path) -> None:
    state = tmp_path / "state"
    state.mkdir(mode=0o700)
    memory = open_memory(state)
    try:
        service = ApplicationService(
            memory,
            memory.records._clock,
            "owner",
            Workspace(state / "workspace", None),
        )
        transport = FakeTelegramTransport()
        telegram = TelegramInterface(
            memory.database,
            transport,
            memory.records._clock,
            frozenset({123}),
            frozenset({456}),
            service,
        )
        assert (
            telegram.handle(
                TelegramUpdate(30, 123, 456, "message", text="/task synthetic revision")
            )
            == "handled"
        )
        assert "task submitted" in transport.messages[-1][1]
        assert memory.database.query("SELECT count(*) FROM tasks") == [(1,)]
        assert telegram.handle(TelegramUpdate(31, 123, 456, "message", text="/status")) == "handled"
        assert "pending=1" in transport.messages[-1][1]
    finally:
        memory.close()


def test_telegram_config_is_an_explicit_optional_allowlist() -> None:
    config = TelegramConfig.model_validate({"allowed_user_ids": [123], "allowed_chat_ids": [456]})
    assert config.allowed_user_ids == (123,)
    assert config.allowed_chat_ids == (456,)


def test_malformed_and_replayed_callbacks_are_safe(interface: TelegramInterface) -> None:
    transport = interface._transport
    assert isinstance(transport, FakeTelegramTransport)
    update = TelegramUpdate(
        40,
        123,
        456,
        "callback",
        callback_data="draft:not-an-id:not-a-code",
    )
    assert interface.handle(update) == "error"
    assert "callbacks require" in transport.messages[-1][1]
    assert interface.handle(update) == "duplicate"
