"""Whole synthetic Telegram conversations through `talos serve` (Task 12).

Simulated transport and simulated workers only: nothing contacts Telegram or a provider."""

import asyncio
from collections.abc import Iterator
from typing import Any

import pytest

from talos.command import control
from tests.layout import Layout
from tests.serve_world import (
    OWNER_CHAT,
    Running,
    awaiting_owner,
    in_thread,
    installation,
    query,
    running,
    short_layout,
)

STRANGER = 777


@pytest.fixture
def layout() -> Iterator[Layout]:
    with short_layout() as built:
        yield built


def slow_workers(run: Running, seconds: float = 0.2) -> None:
    """Real workers take minutes; the notifier samples states, so a run must be seen."""
    assert run.server.parts is not None
    for provider in run.server.parts.scheduler._dispatcher._providers.values():
        original = provider.run

        async def slow(*args: object, _run: Any = original) -> Any:
            await asyncio.sleep(seconds)
            return await _run(*args)

        provider.run = slow  # type: ignore[method-assign,assignment]


def buttons(run: Running) -> list[tuple[str, str]]:
    return [button for _, _, sent in run.transport.sent for button in sent]


def test_full_conversation_task_to_approval(
    layout: Layout, capsys: pytest.CaptureFixture[str]
) -> None:
    """`/task`, start and review notifications, "awaiting your approval", local `draft show`,
    then the Approve button that TALOS sent. The single task's goal then ends."""

    async def scenario() -> None:
        async with running(installation(layout)) as run:
            slow_workers(run)
            writer = await awaiting_owner(run, layout, capsys)
            await run.until(lambda: any("▶️" in text for text in run.texts()), 10)
            await run.until(lambda: any("🟡" in text for text in run.texts()), 10)
            assert any("📋 Task submitted" in text for text in run.texts())
            assert not [data for _, data in buttons(run) if data.startswith("a:")], (
                "no Approve button before the draft was shown locally"
            )

            assert await in_thread(layout, "draft", "show", writer) == 0
            capsys.readouterr()
            run.transport.type_message("/approvals")
            await run.until(lambda: any(d.startswith("a:") for _, d in buttons(run)), 10)
            [approve] = [data for _, data in buttons(run) if data.startswith("a:")]
            run.transport.press(approve)

            await run.until(
                lambda: (
                    query(run, "SELECT acceptance FROM tasks WHERE kind = 'work'")
                    == [("accepted",)]
                ),
                10,
            )
            await run.until(
                lambda: any("✅" in t and "criteria passed" in t for t in run.texts()), 10
            )
            # The press is spent: pressing the same button again changes nothing.
            run.transport.press(approve)
            await run.until(
                lambda: (
                    query(run, "SELECT count(*) FROM telegram_updates WHERE outcome = 'refused'")
                    == [(1,)]
                ),
                10,
            )
            assert query(run, "SELECT state FROM review_requests") == [("approved",)]

    asyncio.run(scenario())


def test_unauthorized_conversation_has_no_effect(layout: Layout) -> None:
    async def scenario() -> None:
        async with running(installation(layout)) as run:
            run.transport.type_message("/task synthetic stranger work", user_id=STRANGER)
            run.transport.type_message("/status", user_id=STRANGER, chat_id=STRANGER)
            run.transport.type_message("/pause", user_id=OWNER_CHAT, chat_type="group")
            run.transport.type_message("/tasks", user_id=OWNER_CHAT, chat_id=STRANGER)
            await run.until(
                lambda: query(run, "SELECT count(*) FROM telegram_updates") == [(4,)], 10
            )
            await asyncio.sleep(0.3)
            assert run.transport.sent == []
            assert run.transport.answers == []
            assert query(run, "SELECT count(*) FROM goals") == [(0,)]
            assert query(run, "SELECT count(*) FROM telegram_outbox") == [(0,)]
            assert query(run, "SELECT DISTINCT kind, outcome, reply_id FROM telegram_updates") == [
                ("ignored", "ignored", None)
            ]
            assert query(run, "SELECT paused FROM telegram_state") == [(0,)]

    asyncio.run(scenario())


def test_restart_mid_conversation(layout: Layout, capsys: pytest.CaptureFixture[str]) -> None:
    """A stop while work waits for a disclosure approval loses nothing and repeats nothing."""
    built = installation(layout)

    async def scenario() -> None:
        async with running(built) as run:
            run.transport.type_message("/task synthetic plan for a week")
            waiting = "SELECT count(*) FROM tasks WHERE wait_reason = 'awaiting_approval'"
            await run.until(lambda: query(run, waiting) != [(0,)], 10)
            offset = run.server.parts.messaging.next_offset()  # type: ignore[union-attr]
        assert not control.socket_path(layout.state).exists()

        async with running(built) as run:
            run.transport.resume_after(offset)
            assert query(run, "SELECT count(*) FROM goals") == [(1,)]
            writer = await awaiting_owner(run, layout, capsys, submit=False)
            run.transport.type_message("/approvals")
            await run.until(lambda: any(writer[:8] in text for text in run.texts()), 10)
            assert query(run, "SELECT count(*) FROM goals") == [(1,)]
            assert query(run, "SELECT count(*) FROM tasks WHERE kind = 'work'") == [(1,)]

    asyncio.run(scenario())
