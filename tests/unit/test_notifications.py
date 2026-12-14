"""Grouped, throttled notifications that never hold content (Task 8)."""

from collections.abc import Iterator
from pathlib import Path

import pytest

from talos.command.messages import render
from talos.command.notify import Notifier
from talos.forge.contract import ProviderStatus
from talos.forge.journal import AttemptOutcome
from talos.memory.approvals import ApprovalStore
from talos.memory.messaging import MessagingStore
from talos.memory.scheduling import SchedulingStore
from talos.models import Classification, ContentItem
from talos.sentinel.policy import Decision, ReasonCode
from tests.builders import label
from tests.memory_world import MemoryWorld, memory_world
from tests.scheduling_world import planned, store_plan
from tests.unit.test_gate_service import awaiting
from tests.unit.test_review_step import step

CHAT = 111


@pytest.fixture
def world(tmp_path: Path) -> Iterator[MemoryWorld]:
    with memory_world(tmp_path / "state") as built:
        yield built


def notifier(world: MemoryWorld, **limits: object) -> Notifier:
    return Notifier(
        world.database,
        MessagingStore(world.database, world.clock),
        SchedulingStore(world.database, world.content, world.clock),
        world.clock,
        CHAT,
        owner_id="owner",
        **limits,  # type: ignore[arg-type]
    )


def sent(world: MemoryWorld) -> list[str]:
    rows = world.database.query("SELECT template, params FROM telegram_outbox ORDER BY outbox_id")
    return [render(str(t), str(p)).text for t, p in rows]


def settle(world: MemoryWorld, note: Notifier) -> None:
    note.tick()
    world.clock.advance(seconds=11)
    note.tick()


def start(world: MemoryWorld, task: str) -> str:
    decision = Decision(allowed=True, reason=ReasonCode.ALLOWED, destination_id="fake-local")
    started = world.journal.begin(task, "fake-local", lambda: decision, vendor="a")
    assert started.execution_id is not None
    return started.execution_id


def finish(world: MemoryWorld, execution: str, status: ProviderStatus) -> None:
    output = None
    if status is ProviderStatus.SUCCESS:
        output = ContentItem(label=label(Classification.PUBLIC), content=b"synthetic draft")
    world.journal.finish(execution, AttemptOutcome(status=status, output=output))


def fail(world: MemoryWorld, task: str) -> None:
    finish(world, start(world, task), ProviderStatus.UNAVAILABLE)


def test_each_event_kind_is_notified_once(world: MemoryWorld) -> None:
    task = store_plan(world, planned("a"))["a"]
    note = notifier(world)
    execution = start(world, task)
    settle(world, note)
    finish(world, execution, ProviderStatus.SUCCESS)
    step(world).advance()  # the scheduler's review bookkeeping accepts an unreviewed draft
    settle(world, note)
    settle(world, note)
    texts = sent(world)
    assert len(texts) == 2
    assert "▶️" in texts[0] and "Running" in texts[0]
    assert "✅" in texts[1]


def test_events_group_per_goal_within_ten_seconds(world: MemoryWorld) -> None:
    ids = store_plan(world, planned("a"), planned("b"))
    note = notifier(world)
    start(world, ids["a"])
    note.tick()
    world.clock.advance(seconds=4)
    start(world, ids["b"])
    note.tick()
    assert sent(world) == []
    world.clock.advance(seconds=7)
    note.tick()
    (text,) = sent(world)
    assert ids["a"][:8] in text and ids["b"][:8] in text


def test_verification_and_revision_progress_are_shown(world: MemoryWorld) -> None:
    awaiting(world)
    settle(world, notifier(world))
    text = sent(world)[-1]
    assert "🟡" in text and "awaiting your approval" in text
    assert "2/2 criteria passed" in text


def test_presented_request_gets_approve_and_reject_buttons(world: MemoryWorld) -> None:
    task = awaiting(world)
    approvals = ApprovalStore(world.database, world.content, world.clock)
    request = approvals.present(task)
    approvals.confirm_presented(request.request_id)
    settle(world, notifier(world))
    rows = world.database.query("SELECT template, params FROM telegram_outbox")
    buttons = render(str(rows[-1][0]), str(rows[-1][1])).buttons
    assert [data[:2] for _, data in buttons] == ["a:", "r:"]


def test_progress_is_limited_to_once_a_minute_per_goal(world: MemoryWorld) -> None:
    ids = store_plan(world, planned("a"), planned("b"))
    note = notifier(world)
    start(world, ids["a"])
    settle(world, note)
    start(world, ids["b"])
    settle(world, note)
    assert len(sent(world)) == 1
    world.clock.advance(seconds=60)
    note.tick()
    assert len(sent(world)) == 2


def test_hourly_cap_becomes_a_summary(world: MemoryWorld) -> None:
    note = notifier(world, hourly_cap=3)
    for n in range(6):
        task = store_plan(world, planned(f"t{n}"))[f"t{n}"]
        start(world, task)
        settle(world, note)
    texts = sent(world)
    assert len(texts) == 3
    world.clock.advance(hours=1)
    note.tick()
    assert "Summary of the last hour" in sent(world)[-1]
    assert "3 updates held back" in sent(world)[-1]


def test_failures_and_approvals_are_sent_beyond_the_hourly_cap(world: MemoryWorld) -> None:
    note = notifier(world, hourly_cap=1)
    first = store_plan(world, planned("s"))["s"]
    start(world, first)
    settle(world, note)
    for n in range(3):
        task = store_plan(world, planned(f"f{n}"))[f"f{n}"]
        fail(world, task)
        settle(world, note)
    texts = sent(world)
    assert len(texts) == 4
    assert sum("❌" in text for text in texts) == 3


def test_the_summary_goes_before_new_progress_when_a_slot_frees(world: MemoryWorld) -> None:
    note = notifier(world, hourly_cap=1)
    for n in range(2):
        task = store_plan(world, planned(f"t{n}"))[f"t{n}"]
        start(world, task)
        settle(world, note)
    assert len(sent(world)) == 1
    world.clock.advance(minutes=59, seconds=40)
    later = store_plan(world, planned("late"))["late"]
    start(world, later)
    note.tick()  # first seen while the hour is still full
    world.clock.advance(seconds=11)
    note.tick()  # due in the same tick as the slot frees
    assert "Summary of the last hour" in sent(world)[1]


def test_restart_repeats_no_notification(world: MemoryWorld) -> None:
    task = store_plan(world, planned("a"))["a"]
    fail(world, task)
    settle(world, notifier(world))
    settle(world, notifier(world))  # a new process
    assert len(sent(world)) == 1


def test_stopped_and_review_tasks_are_not_announced(world: MemoryWorld) -> None:
    task = store_plan(world, planned("a"))["a"]
    SchedulingStore(world.database, world.content, world.clock).request_cancel(task)
    settle(world, notifier(world))
    assert sent(world) == []


def test_notifications_hold_no_content(world: MemoryWorld) -> None:
    awaiting(world)
    task = store_plan(world, planned("x"))["x"]
    fail(world, task)
    settle(world, notifier(world))
    stored = [
        bytes(row[0]) if isinstance(row[0], bytes) else str(row[0]).encode()
        for row in world.database.query("SELECT params FROM telegram_outbox")
    ]
    texts = [text.encode() for text in sent(world)]
    files = (world.state / "memory" / "content").rglob("*")
    blobs = [p.read_bytes() for p in files if p.is_file() and not p.read_bytes().startswith(b"{")]
    assert blobs
    for blob in blobs:
        for piece in (blob[i : i + 12] for i in range(0, max(1, len(blob) - 12), 6)):
            if len(piece) < 12 or not piece.strip():
                continue
            assert all(piece not in data for data in stored + texts)
