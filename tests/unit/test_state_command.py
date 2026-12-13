"""The owner's commands for durable state."""

from collections.abc import Iterator

import pytest

from talos.__main__ import main
from talos.memory.database import Database
from talos.memory.recovery import Memory, open_memory
from talos.models import Classification
from tests.builders import exact, item
from tests.layout import Layout
from tests.memory_world import CRITERIA, GOAL_TEXT, REQUIREMENTS, make_goal, make_task

MARKER = "synthetic-marker-3c9"


def command(layout: Layout, *arguments: str) -> int:
    config = str(layout.write_config())
    return main([*arguments, "--config", config], env={}, package_dir=layout.package)


@pytest.fixture
def memory(layout: Layout) -> Iterator[Memory]:
    layout.write_config()
    opened = open_memory(layout.state)
    yield opened
    opened.close()


def add_task(memory: Memory, text: bytes = GOAL_TEXT) -> str:
    goal = make_goal()
    memory.records.create_goal(goal, text)
    task = make_task(goal.goal_id)
    memory.records.create_task(task, REQUIREMENTS, CRITERIA)
    return task.task_id


def test_check_on_new_healthy_and_damaged_state(
    layout: Layout, capsys: pytest.CaptureFixture[str]
) -> None:
    assert command(layout, "state", "check") == 1
    captured = capsys.readouterr()
    assert "no state database" in captured.err
    assert not (layout.state / "memory").exists()
    opened = open_memory(layout.state)
    add_task(opened)
    digest = str(opened.database.query("SELECT requirements_digest FROM tasks")[0][0])
    opened.close()
    assert command(layout, "state", "check") == 0
    out = capsys.readouterr().out
    assert "schema version 5" in out
    assert "pending migrations 0" in out
    assert "problems none" in out
    (layout.state / "memory" / "content" / digest).write_bytes(b"altered")
    assert command(layout, "state", "check") == 1
    assert f"damaged {digest}" in capsys.readouterr().out


def test_check_changes_nothing(layout: Layout) -> None:
    opened = open_memory(layout.state)
    add_task(opened)
    opened.close()
    base = layout.state / "memory"
    before = {p.name: p.read_bytes() for p in base.rglob("*") if p.is_file()}
    assert command(layout, "state", "check") == 0
    after = {p.name: p.read_bytes() for p in base.rglob("*") if p.is_file()}
    assert after == before


def test_list_shows_interrupted(
    layout: Layout, memory: Memory, capsys: pytest.CaptureFixture[str]
) -> None:
    task_id = add_task(memory)
    with memory.database.transaction():
        memory.database.execute("UPDATE tasks SET state = 'running'")
    memory.close()
    assert command(layout, "state", "list") == 0
    out = capsys.readouterr().out
    assert task_id in out
    assert "interrupted" in out  # reconciled when the command opened the state


def test_list_with_nothing_unfinished(layout: Layout, capsys: pytest.CaptureFixture[str]) -> None:
    assert command(layout, "state", "list") == 0
    assert "no unfinished work" in capsys.readouterr().out


def test_purge_reports_counts(
    layout: Layout, memory: Memory, capsys: pytest.CaptureFixture[str]
) -> None:
    task_id = add_task(memory)
    memory.records.cancel_task(task_id)
    memory.close()
    assert command(layout, "state", "purge") == 0
    out = capsys.readouterr().out
    assert "content files removed 0" in out
    assert "goals removed 0" in out  # too recent to expire


def test_revoke_all_leaves_no_usable_grant(
    layout: Layout, memory: Memory, capsys: pytest.CaptureFixture[str]
) -> None:
    content = item(Classification.CONFIDENTIAL)
    memory.grants.add(exact(content.digest, grant_id="g1"))
    memory.grants.add(exact(content.digest, grant_id="g2"))
    memory.close()
    assert command(layout, "grants", "revoke-all") == 0
    assert "revoked 2" in capsys.readouterr().out
    reopened = open_memory(layout.state)
    try:
        assert reopened.grants.usable() == ()
    finally:
        reopened.close()
    assert command(layout, "grants", "revoke-all") == 0
    assert "revoked 0" in capsys.readouterr().out


@pytest.mark.parametrize(
    "arguments",
    [("state", "check"), ("state", "list"), ("state", "purge"), ("grants", "revoke-all")],
)
def test_commands_refuse_while_state_is_held(
    layout: Layout, memory: Memory, arguments: tuple[str, ...], capsys: pytest.CaptureFixture[str]
) -> None:
    assert command(layout, *arguments) == 1
    assert "another TALOS process" in capsys.readouterr().err


def test_output_has_no_content(
    layout: Layout, memory: Memory, capsys: pytest.CaptureFixture[str]
) -> None:
    add_task(memory, MARKER.encode())
    memory.close()
    for arguments in (("state", "list"), ("state", "purge"), ("state", "check")):
        command(layout, *arguments)
    captured = capsys.readouterr()
    assert MARKER not in captured.out + captured.err


def test_database_is_released_after_each_command(layout: Layout) -> None:
    command(layout, "state", "list")
    Database.open(layout.state).close()
