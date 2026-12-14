"""The Bot API transport over a fake HTTP layer. No test contacts Telegram (D-063)."""

import asyncio
import json
import logging
import socket
from collections.abc import Iterator
from typing import Any

import pytest
from telegram.request import BaseRequest, RequestData

from talos.command.botapi import BotApiTransport
from talos.command.telegram import Rejected, RetryAfter, Unavailable
from talos.errors import ConfigError

TOKEN = "123456789:" + "F" * 35  # synthetic, never valid


@pytest.fixture(autouse=True)
def no_network(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    real = socket.socket

    def refuse(*args: object, **kwargs: object) -> None:
        raise AssertionError("a test tried to open a network connection")

    class LocalOnly(real):  # type: ignore[misc,valid-type]
        def __init__(self, family: int = -1, *args: object, **kwargs: object) -> None:
            if family in (socket.AF_INET, socket.AF_INET6):
                refuse()
            super().__init__(family, *args, **kwargs)

    monkeypatch.setattr(socket, "socket", LocalOnly)
    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    yield


class FakeHttp(BaseRequest):
    """Answers Bot API calls from a script; records the method and parameters."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.replies: dict[str, list[tuple[int, dict[str, Any]]]] = {}

    def script(self, method: str, status: int, body: dict[str, Any]) -> None:
        self.replies.setdefault(method, []).append((status, body))

    async def initialize(self) -> None:
        return None

    async def shutdown(self) -> None:
        return None

    @property
    def read_timeout(self) -> float | None:
        return 5.0

    async def do_request(  # type: ignore[override]
        self, url: str, method: str, request_data: RequestData | None = None, **timeouts: object
    ) -> tuple[int, bytes]:
        name = url.rsplit("/", 1)[-1]
        params = {} if request_data is None else dict(request_data.parameters)
        self.calls.append((name, params))
        queue = self.replies.get(name)
        if queue:
            status, body = queue.pop(0)
        elif name == "getMe":
            status, body = (
                200,
                {
                    "ok": True,
                    "result": {"id": 1, "is_bot": True, "first_name": "t", "username": "t_bot"},
                },
            )
        elif name == "getWebhookInfo":
            status, body = (
                200,
                {
                    "ok": True,
                    "result": {
                        "url": "",
                        "has_custom_certificate": False,
                        "pending_update_count": 0,
                    },
                },
            )
        else:
            status, body = 200, {"ok": True, "result": True}
        return status, json.dumps(body).encode()


def message(update_id: int, text: str, chat_type: str = "private") -> dict[str, Any]:
    return {
        "update_id": update_id,
        "message": {
            "message_id": update_id,
            "date": 0,
            "chat": {"id": 4242, "type": chat_type},
            "from": {"id": 4242, "is_bot": False, "first_name": "o"},
            "text": text,
        },
    }


def callback(update_id: int, data: str) -> dict[str, Any]:
    return {
        "update_id": update_id,
        "callback_query": {
            "id": "cbq1",
            "chat_instance": "x",
            "from": {"id": 4242, "is_bot": False, "first_name": "o"},
            "data": data,
            "message": {"message_id": 3, "date": 0, "chat": {"id": 4242, "type": "private"}},
        },
    }


def transport(http: FakeHttp) -> BotApiTransport:
    return BotApiTransport(TOKEN, request=http, get_updates_request=http)


def run(coroutine: Any) -> Any:
    return asyncio.run(coroutine)


def test_long_poll_passes_the_stored_offset_and_maps_updates() -> None:
    http = FakeHttp()
    http.script(
        "getUpdates", 200, {"ok": True, "result": [message(7, "/status"), callback(8, "a:x:y")]}
    )
    bot = transport(http)

    async def scenario() -> list[Any]:
        await bot.start()
        return await bot.get_updates(7, 50)

    first, second = run(scenario())
    name, params = http.calls[-1]
    assert name == "getUpdates"
    assert params["offset"] == 7 and params["timeout"] == 50
    assert params["allowed_updates"] == ["message", "callback_query"]
    assert (first.kind, first.user_id, first.chat_id, first.chat_type, first.text) == (
        "message",
        4242,
        4242,
        "private",
        "/status",
    )
    assert (second.kind, second.callback_id, second.callback_data) == ("callback", "cbq1", "a:x:y")


def test_other_update_types_are_marked_other() -> None:
    http = FakeHttp()
    edited = message(9, "/status")
    edited["edited_message"] = edited.pop("message")
    http.script("getUpdates", 200, {"ok": True, "result": [edited]})
    bot = transport(http)

    async def scenario() -> list[Any]:
        await bot.start()
        return await bot.get_updates(0, 1)

    (update,) = run(scenario())
    assert update.kind == "other" and update.update_id == 9


@pytest.mark.parametrize(
    ("status", "body", "expected"),
    [
        (
            429,
            {
                "ok": False,
                "error_code": 429,
                "description": "Too Many Requests",
                "parameters": {"retry_after": 17},
            },
            RetryAfter,
        ),
        (502, {"ok": False, "error_code": 502, "description": "Bad Gateway"}, Unavailable),
        (
            400,
            {"ok": False, "error_code": 400, "description": "Bad Request: chat not found"},
            Rejected,
        ),
        (
            403,
            {"ok": False, "error_code": 403, "description": "Forbidden: bot was blocked"},
            Rejected,
        ),
    ],
)
def test_errors_map_to_transport_errors(status: int, body: dict[str, Any], expected: type) -> None:
    http = FakeHttp()
    http.script("sendMessage", status, body)
    bot = transport(http)

    async def scenario() -> None:
        await bot.start()
        await bot.send(4242, "hello", ())

    with pytest.raises(expected) as caught:
        run(scenario())
    assert str(caught.value) == ""
    if expected is RetryAfter:
        assert caught.value.seconds == 17  # type: ignore[attr-defined]


def test_webhook_set_refuses_to_start() -> None:
    http = FakeHttp()
    http.script(
        "getWebhookInfo",
        200,
        {
            "ok": True,
            "result": {
                "url": "https://example.invalid/hook",
                "has_custom_certificate": False,
                "pending_update_count": 0,
            },
        },
    )
    with pytest.raises(ConfigError, match="webhook"):
        run(transport(http).start())
    assert all(name != "deleteWebhook" for name, _ in http.calls)


def test_buttons_become_an_inline_keyboard() -> None:
    http = FakeHttp()
    bot = transport(http)

    async def scenario() -> None:
        await bot.start()
        await bot.send(4242, "text", (("Approve", "a:1:2"), ("Reject", "r:1:2")))
        await bot.answer_callback("cbq1", "Approved")

    run(scenario())
    (send,) = [params for name, params in http.calls if name == "sendMessage"]
    markup = send["reply_markup"]
    assert [b["callback_data"] for row in markup["inline_keyboard"] for b in row] == [
        "a:1:2",
        "r:1:2",
    ]
    assert any(name == "answerCallbackQuery" for name, _ in http.calls)


def test_token_never_appears_in_repr_errors_or_logs(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    http = FakeHttp()
    http.script("sendMessage", 400, {"ok": False, "error_code": 400, "description": "Bad Request"})
    bot = transport(http)

    async def scenario() -> None:
        await bot.start()
        await bot.send(4242, "x", ())

    with pytest.raises(Rejected) as caught:
        run(scenario())
    assert TOKEN not in repr(bot) and TOKEN not in str(caught.value)
    assert caught.value.__cause__ is None and caught.value.__suppress_context__
    assert TOKEN not in caplog.text
    assert TOKEN.split(":")[1] not in caplog.text
