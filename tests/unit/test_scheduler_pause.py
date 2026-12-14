"""Pausing dispatch: nothing new launches, in-flight work finishes, resume continues."""

import asyncio

from talos.memory.messaging import MessagingStore
from tests.layout import Layout
from tests.scheduler_world import build_scheduler
from tests.scheduling_world import planned, store_plan


def test_paused_scheduler_launches_nothing_until_resumed(layout: Layout) -> None:
    world = build_scheduler(layout)
    messaging = MessagingStore(world.memory.database, world.memory.clock)
    world.scheduler.set_pause_source(messaging.paused)
    task = store_plan(world.memory, planned("a"))["a"]
    messaging.set_paused("telegram")
    asyncio.run(world.scheduler.run_until_idle())
    assert world.state(task) == "pending"
    assert world.cloud.calls == [] and world.local.calls == []
    messaging.set_paused(None)
    world.scheduler.wake_owner()
    asyncio.run(world.scheduler.run_until_idle())
    assert world.state(task) == "draft_ready"
