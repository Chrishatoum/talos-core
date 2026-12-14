"""Restarting `talos serve` repeats nothing and loses nothing (Task 9)."""

import asyncio
from collections.abc import Iterator

import pytest

from talos.command.telegram import TelegramUpdate
from talos.forge.contract import ProviderReply
from tests.layout import Layout
from tests.serve_world import OWNER_CHAT, installation, running, short_layout


@pytest.fixture
def layout() -> Iterator[Layout]:
    """Socket paths must be short, so these tests use a short temporary directory."""
    with short_layout() as built:
        yield built


def _count(run, sql: str) -> int:  # type: ignore[no-untyped-def]
    return int(str(run.server.parts.memory.database.query(sql)[0][0]))


def test_restart_during_an_attempt_never_runs_it_again_by_itself(layout: Layout) -> None:
    async def hang(*args: object) -> ProviderReply:
        await asyncio.sleep(60)
        return ProviderReply("never")

    async def first() -> None:
        async with running(installation(layout, level="none"), in_flight_wait=0.1) as run:
            parts = run.server.parts
            assert parts is not None
            for provider in parts.scheduler._dispatcher._providers.values():
                provider.run = hang  # type: ignore[method-assign,assignment]
            run.transport.type_message("/task synthetic")
            await run.until(lambda: bool(parts.scheduler.in_flight()))

    async def second() -> None:
        async with running(installation(layout, level="none")) as run:
            await run.until(lambda: any("Interrupted" in text for text in run.texts()))
            await asyncio.sleep(0.2)
            assert _count(run, "SELECT count(*) FROM goals") == 1
            assert _count(run, "SELECT count(*) FROM executions") == 1
            assert _count(run, "SELECT count(*) FROM tasks WHERE state = 'interrupted'") == 1

    asyncio.run(first())
    asyncio.run(second())


def test_a_redelivered_update_after_restart_is_a_duplicate(layout: Layout) -> None:
    update = TelegramUpdate(
        update_id=500,
        kind="message",
        user_id=OWNER_CHAT,
        chat_id=OWNER_CHAT,
        chat_type="private",
        text="/task synthetic",
    )

    async def deliver() -> int:
        async with running(installation(layout, level="none")) as run:
            run.transport._queue.put_nowait(update)
            await run.until(lambda: _count(run, "SELECT count(*) FROM telegram_updates") >= 1)
            return _count(run, "SELECT count(*) FROM goals")

    assert asyncio.run(deliver()) == 1
    assert asyncio.run(deliver()) == 1
