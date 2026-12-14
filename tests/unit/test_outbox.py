"""The outbox sender: in order, rate limited, durable across restarts (Task 7)."""

import asyncio
from collections.abc import Iterator
from pathlib import Path

import pytest

from talos.command.messages import Template, encode
from talos.command.outbox import OutboxSender
from talos.command.telegram import Rejected, RetryAfter, Unavailable
from talos.memory.messaging import MessagingStore
from tests.fakes.telegram import FakeTransport
from tests.memory_world import MemoryWorld, memory_world


class Time:
    def __init__(self) -> None:
        self.now = 0.0
        self.slept: list[float] = []

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds


@pytest.fixture
def world(tmp_path: Path) -> Iterator[MemoryWorld]:
    with memory_world(tmp_path / "state") as built:
        yield built


def queue(world: MemoryWorld, count: int, chat: int = 111) -> MessagingStore:
    store = MessagingStore(world.database, world.clock)
    with world.database.transaction():
        for _ in range(count):
            store.enqueue(chat, Template.HELP.value, encode(Template.HELP, {}))
    return store


def sender(world: MemoryWorld, transport: FakeTransport, time: Time) -> OutboxSender:
    return OutboxSender(
        MessagingStore(world.database, world.clock), transport, clock=time, sleep=time.sleep
    )


def unsent(world: MemoryWorld) -> int:
    rows = world.database.query(
        "SELECT count(*) FROM telegram_outbox WHERE sent_at IS NULL AND failed_at IS NULL"
    )
    return int(str(rows[0][0]))


def test_sends_in_order_and_marks_sent(world: MemoryWorld) -> None:
    store = queue(world, 3)
    transport, time = FakeTransport(), Time()
    asyncio.run(sender(world, transport, time).drain())
    assert len(transport.sent) == 3
    assert store.pending() == []
    assert all("/task" in text for _, text, _ in transport.sent)


def test_one_message_per_second_per_chat(world: MemoryWorld) -> None:
    queue(world, 3)
    transport, time = FakeTransport(), Time()
    asyncio.run(sender(world, transport, time).drain())
    assert sum(time.slept) >= 2.0


def test_retry_after_is_waited(world: MemoryWorld) -> None:
    queue(world, 1)
    transport, time = FakeTransport(), Time()
    transport.send_errors.append(RetryAfter(17))
    asyncio.run(sender(world, transport, time).drain())
    assert 17 in time.slept
    assert len(transport.sent) == 1


def test_network_errors_back_off(world: MemoryWorld) -> None:
    queue(world, 1)
    transport, time = FakeTransport(), Time()
    transport.send_errors.extend(Unavailable() for _ in range(8))
    asyncio.run(sender(world, transport, time).drain())
    waits = [s for s in time.slept if s >= 1]
    assert waits[:7] == [1, 2, 4, 8, 16, 32, 60]
    assert len(transport.sent) == 1


def test_unsent_messages_survive_restart(world: MemoryWorld) -> None:
    queue(world, 2)
    transport, time = FakeTransport(), Time()
    transport.send_errors.append(Unavailable())

    async def stop_early() -> None:
        sending = sender(world, transport, time)
        await sending.send_one()  # fails and leaves the row queued

    asyncio.run(stop_early())
    assert unsent(world) == 2
    asyncio.run(sender(world, FakeTransport(), Time()).drain())  # a fresh process
    assert unsent(world) == 0


def test_permanent_failure_is_recorded_not_retried(world: MemoryWorld) -> None:
    queue(world, 2)
    transport, time = FakeTransport(), Time()
    transport.send_errors.append(Rejected())
    asyncio.run(sender(world, transport, time).drain())
    failed = world.database.query(
        "SELECT count(*) FROM telegram_outbox WHERE failed_at IS NOT NULL"
    )
    assert failed == [(1,)]
    assert len(transport.sent) == 1


def test_a_row_that_cannot_be_rendered_is_failed_not_sent(world: MemoryWorld) -> None:
    store = MessagingStore(world.database, world.clock)
    with world.database.transaction():
        store.enqueue(111, "status", "{}")
    transport = FakeTransport()
    asyncio.run(sender(world, transport, Time()).drain())
    assert transport.sent == []
    assert unsent(world) == 0
