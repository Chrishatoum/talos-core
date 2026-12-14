"""Phone menu, private decisions and authorization with synthetic state only."""

import asyncio
from pathlib import Path
from typing import Any

import pytest

from talos.command.inbox import perform
from talos.command.messages import render
from talos.errors import ConflictError
from tests.memory_world import memory_world
from tests.serve_world import installation, query, running, short_layout
from tests.telegram_world import STRANGER, telegram_world


def test_navigation_cannot_invoke_writes(tmp_path: Path) -> None:
    with memory_world(tmp_path / "state") as memory:
        w = telegram_world(memory)
        w.send(w.message("/start"))
        template, params = memory.database.query("SELECT template,params FROM telegram_outbox")[0]
        buttons = render(str(template), str(params)).buttons
        assert len(buttons) == 6
        for _, data in buttons:
            assert len(data.encode()) <= 64
            assert w.interface.process(w.press(data)).outcome == "handled"
        for data in ("menu:pause", "menu:cancel", "menu:task", "menu:approve"):
            assert w.interface.process(w.press(data)).outcome == "refused"
        assert not w.messaging.paused()
        assert w.interface.process(w.press("menu:tasks", user=STRANGER)).outcome == "ignored"
        assert memory.database.query("SELECT count(*) FROM tasks") == [(0,)]


def test_browser_has_no_override_or_task_control(tmp_path: Path) -> None:
    with pytest.raises(ConflictError, match="unavailable"):
        perform(
            tmp_path,
            {"type": "draft_approve", "request": "a" * 32, "code": "f" * 12, "override": True},
        )
    with pytest.raises(ConflictError, match="unavailable"):
        perform(tmp_path, {"type": "task_cancel", "task": "a" * 32})


@pytest.mark.parametrize("via_telegram", [True, False])
def test_private_inbox(via_telegram: bool) -> None:
    async def scenario() -> None:
        with short_layout() as layout:
            async with running(installation(layout)) as run:

                async def call(kind: str, **args: object) -> dict[str, Any]:
                    return await asyncio.to_thread(perform, layout.state, {"type": kind, **args})

                run.transport.type_message("/task synthetic exam")
                await run.until(
                    lambda: bool(
                        query(
                            run, "SELECT task_id FROM tasks WHERE wait_reason='awaiting_approval'"
                        )
                    )
                )
                [entry] = (await call("review_cards"))["entries"]
                assert entry["kind"] == "disclosure"

                async def share(hours: int) -> dict[str, str]:
                    card = await call("sharing_card", task=entry["task"], grant_hours=hours)
                    assert "reusable" in card["text"]
                    return {"request": card["request_id"], "code": card["code"]}

                old = await share(24)
                current = await share(1)
                with pytest.raises(ConflictError):
                    await call("disclosure_approve", **old)
                await call("disclosure_approve", **current)
                await run.until(
                    lambda: bool(
                        query(run, "SELECT task_id FROM tasks WHERE acceptance='awaiting_owner'")
                    )
                )
                [entry] = (await call("review_cards"))["entries"]
                card = await call("draft_card", task=entry["task"])
                assert not card["override"] and "--- draft" in card["text"]
                assert query(run, "SELECT presented_locally_at FROM review_requests") == [(None,)]
                req, code = card["request_id"], card["code"]
                if via_telegram:
                    await call("draft_confirm", request=req)
                    run.transport.press(f"a:{req}:{code}")
                else:
                    await call("draft_approve", request=req, code=code)
                await run.until(
                    lambda: query(run, "SELECT state FROM review_requests") == [("approved",)]
                )
                assert not (await call("review_cards"))["entries"]
                with pytest.raises(ConflictError):
                    await call("draft_approve", request=req, code=code)

    asyncio.run(scenario())


def test_private_page_requires_local_origin_and_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import socket

    from talos.command import inbox

    host = "127.0.0.1:8765"
    server = object.__new__(inbox.PrivateInbox)
    server.host = host
    server.state = tmp_path
    server.key = "synthetic-key"
    calls = []

    def respond(state: Path, data: object) -> dict[str, object]:
        calls.append(data)
        return {"ok": True}

    monkeypatch.setattr(inbox, "perform", respond)

    def send(origin: str, key: str, address: str = host) -> bytes:
        client, peer = socket.socketpair()
        with client, peer:
            client.sendall(
                (
                    f"POST /review HTTP/1.0\r\nHost: {address}\r\nOrigin: {origin}\r\n"
                    f"Authorization: Bearer {key}\r\nContent-Type: application/json\r\n"
                    "Content-Length: 2\r\n\r\n{}"
                ).encode()
            )
            inbox.Handler(peer, ("127.0.0.1", 1), server)
            peer.shutdown(socket.SHUT_WR)
            return client.recv(4096)

    assert b"403" in send("http://" + host, "bad")
    assert b"403" in send("https://wrong.invalid", server.key)
    assert b"403" in send("http://" + host, server.key, "wrong.invalid")
    assert not calls
    response = send("http://" + host, server.key)
    assert b"200 OK" in response and b"Cache-Control: no-store" in response
    assert calls == [{}]
