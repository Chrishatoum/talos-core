"""Commands and bound callbacks (findings 2, 4; D-065)."""

from collections.abc import Iterator
from pathlib import Path

import pytest

from talos.command.messages import approval_buttons, render
from talos.memory.approvals import ApprovalStore
from tests.memory_world import memory_world
from tests.telegram_world import TelegramWorld, telegram_world
from tests.unit.test_gate_service import awaiting, failed


@pytest.fixture
def world(tmp_path: Path) -> Iterator[TelegramWorld]:
    with memory_world(tmp_path / "state") as memory:
        yield telegram_world(memory)


def approvals(world: TelegramWorld) -> ApprovalStore:
    return ApprovalStore(world.memory.database, world.memory.content, world.memory.clock)


def presented(world: TelegramWorld, task: str, *, confirm: bool = True) -> tuple[str, str]:
    request = approvals(world).present(task)
    if confirm:
        approvals(world).confirm_presented(request.request_id)
    return request.request_id, request.code


def acceptance(world: TelegramWorld, task: str) -> str:
    return str(
        world.memory.database.query("SELECT acceptance FROM tasks WHERE task_id = ?", (task,))[0][0]
    )


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ("/start", "TALOS"),
        ("/help", "/task"),
        ("/status", "Running 0"),
        ("/tasks", "No active tasks"),
        ("/workers", "fake-cloud"),
        ("/limits", "unknown"),
        ("/approvals", "Nothing waits"),
        ("/history", "No finished tasks"),
        ("/pause", "paused"),
        ("/resume", "resumed"),
        ("/cancel", "/cancel <task>"),
        ("/frobnicate", "/help"),
    ],
)
def test_each_command_replies(world: TelegramWorld, command: str, expected: str) -> None:
    world.send(world.message(command))
    assert expected in world.last()


def test_task_command_reports_the_label_and_level(world: TelegramWorld) -> None:
    world.send(world.message("/task confidential: synthetic plan"))
    text = world.last()
    assert "confidential" in text
    assert "independent review and your approval" in text
    assert "synthetic plan" not in text


def test_pause_and_resume_survive_and_are_reported(world: TelegramWorld) -> None:
    world.send(world.message("/pause"))
    assert world.messaging.paused()
    world.send(world.message("/status"))
    assert "Dispatch paused" in world.last()
    world.send(world.message("/resume"))
    assert not world.messaging.paused()


def test_cancel_by_prefix(world: TelegramWorld) -> None:
    task = world.service.submit("synthetic").task_id
    world.send(world.message(f"/cancel {task[:8]}"))
    assert "Cancelled" in world.last()
    assert world.memory.database.query("SELECT state FROM tasks") == [("cancelled",)]
    world.send(world.message("/cancel zzzz"))
    assert "at least 8" in world.last()


def test_callback_approves_only_a_locally_presented_request(world: TelegramWorld) -> None:
    task = awaiting(world.memory)
    request_id, code = presented(world, task, confirm=False)
    answer = world.send(world.press(f"a:{request_id}:{code}"))
    assert answer is not None and "locally" in answer
    assert acceptance(world, task) == "awaiting_owner"
    approvals(world).confirm_presented(request_id)
    world.send(world.press(f"a:{request_id}:{code}"))
    assert acceptance(world, task) == "accepted"
    assert world.control.woken >= 1


def test_replayed_callback_changes_nothing(world: TelegramWorld) -> None:
    task = awaiting(world.memory)
    request_id, code = presented(world, task)
    world.send(world.press(f"r:{request_id}:{code}"))
    second = world.send(world.press(f"a:{request_id}:{code}"))
    assert second is not None and "no longer" in second.lower()
    assert acceptance(world, task) == "awaiting_owner"


def test_callback_on_superseded_or_expired_request_changes_nothing(world: TelegramWorld) -> None:
    task = awaiting(world.memory)
    request_id, code = presented(world, task)
    world.memory.clock.advance(hours=25)
    world.send(world.press(f"a:{request_id}:{code}"))
    assert "expired" in world.last()
    assert acceptance(world, task) == "awaiting_owner"


def test_wrong_code_changes_nothing(world: TelegramWorld) -> None:
    task = awaiting(world.memory)
    request_id, _ = presented(world, task)
    world.send(world.press(f"a:{request_id}:000000000000"))
    assert acceptance(world, task) == "awaiting_owner"


def test_override_needed_is_refused_in_telegram(world: TelegramWorld) -> None:
    task = failed(world.memory)
    request_id, code = presented(world, task)
    world.send(world.press(f"a:{request_id}:{code}"))
    assert "locally" in world.last()
    assert acceptance(world, task) == "review_failed"


def test_disclosure_callback_is_refused_and_issues_no_grant(world: TelegramWorld) -> None:
    before = world.memory.database.query("SELECT count(*) FROM grants")
    for data in ("d:" + "a" * 32 + ":abcdefabcdef", "disclosure:x:y", "a:short", "zz"):
        answer = world.send(world.press(data))
        assert answer is not None
    assert world.memory.database.query("SELECT count(*) FROM grants") == before
    assert any("local" in text for text in world.replies())


def test_callback_data_fits_64_bytes() -> None:
    buttons = approval_buttons("f" * 32, "abcdef012345")
    assert all(len(data.encode()) <= 64 for _, data in buttons)


def test_every_callback_is_answered(world: TelegramWorld) -> None:
    for data in ("a:" + "0" * 32 + ":000000000000", "nonsense", ""):
        assert world.send(world.press(data)) is not None


def test_approvals_offers_buttons_only_for_presented_drafts(world: TelegramWorld) -> None:
    task = awaiting(world.memory)
    world.send(world.message("/approvals"))
    template, params = world.memory.database.query(
        "SELECT template, params FROM telegram_outbox ORDER BY outbox_id DESC LIMIT 1"
    )[0]
    assert render(str(template), str(params)).buttons == ()
    assert "draft show" in world.last()
    request_id, code = presented(world, task)
    world.send(world.message("/approvals"))
    template, params = world.memory.database.query(
        "SELECT template, params FROM telegram_outbox ORDER BY outbox_id DESC LIMIT 1"
    )[0]
    assert render(str(template), str(params)).buttons == approval_buttons(request_id, code)
