"""The gate service: show, diff, inbox and the draft commands (R3, F2)."""

from collections.abc import Iterator
from pathlib import Path

import pytest

from talos.__main__ import main
from talos.council.checks import StructureChecks
from talos.council.levels import ReviewLevel
from talos.errors import ConflictError
from talos.gate.service import GateService
from talos.memory.records import parse_time
from talos.memory.recovery import Memory, open_memory
from tests.layout import Layout
from tests.memory_world import MemoryWorld, memory_world
from tests.scheduling_world import finish_with_draft
from tests.unit.test_review_step import L, at_ceiling, plan, review, step, verdict
from tests.unit.test_task_commands import world_of

OWNER = "owner"
TEXT = b"synthetic draft line\n\x1b[31mred\x1b[0m\n"


@pytest.fixture
def world(tmp_path: Path) -> Iterator[MemoryWorld]:
    with memory_world(tmp_path / "state") as built:
        yield built


def gate(world: MemoryWorld, owner: str = OWNER) -> GateService:
    memory = Memory(world.database, world.content, world.records, world.grants, world.journal)
    return GateService(memory, world.clock, owner)


def awaiting(world: MemoryWorld, level: ReviewLevel = L.INDEPENDENT_AND_OWNER) -> str:
    ids = plan(world, level, budget=2)
    finish_with_draft(world, ids["w"], b"first version\n")
    step(world).advance()
    review(world, verdict("fail", "fail", "fix c2"))
    finish_with_draft(world, ids["w"], TEXT)
    step(world).advance()
    review(world, verdict())
    return ids["w"]


def failed(world: MemoryWorld) -> str:
    ids = plan(world, L.CHECKS, checks=StructureChecks(max_bytes=1), budget=8)
    at_ceiling(world, ids["w"])
    finish_with_draft(world, ids["w"], b"too long")
    step(world).advance()
    return ids["w"]


def open_requests(world: MemoryWorld) -> list[tuple[object, ...]]:
    return world.database.query("SELECT request_id FROM review_requests WHERE state = 'open'")


def test_show_prints_header_diff_and_sanitized_draft(world: MemoryWorld) -> None:
    task = awaiting(world)
    text = gate(world).show(task)
    request = world.database.query("SELECT request_id, digest, expires_at FROM review_requests")
    assert len(request) == 1
    request_id, digest, expires = request[0]
    local = parse_time(expires).astimezone().strftime("%Y-%m-%d %H:%M %Z")
    assert "version v2 of 2" in text
    assert str(request_id) in text and str(digest)[:12] in text and local in text
    assert "-first version" in text and "+synthetic draft line" in text
    assert "\\x1b[31mred" in text and "\x1b" not in text


def test_show_names_the_review_outcome_and_the_override_flag(world: MemoryWorld) -> None:
    task = failed(world)
    text = gate(world).show(task)
    assert "Review failed: your decision" in text
    assert "checks failed" in text
    assert "--override-review" in text
    assert "Verified" not in text


def test_show_older_version_opens_no_request(world: MemoryWorld) -> None:
    task = awaiting(world)
    text = gate(world).show(task, version=1)
    assert "version v1 of 2" in text and "first version" in text
    assert open_requests(world) == []
    assert "review request" not in text


def test_show_refuses_another_owner(world: MemoryWorld) -> None:
    task = awaiting(world)
    with pytest.raises(ConflictError):
        gate(world, "someone-else").show(task)
    assert open_requests(world) == []


def test_diff_defaults_to_previous_and_current(world: MemoryWorld) -> None:
    task = awaiting(world)
    text = gate(world).diff(task, None, None)
    assert "--- v1" in text and "+++ v2" in text and "-first version" in text
    assert gate(world).diff(task, 2, 2) == ""


def test_write_exact_writes_bytes_and_never_overwrites(world: MemoryWorld, tmp_path: Path) -> None:
    task = awaiting(world)
    target = tmp_path / "out.md"
    gate(world).write_exact(task, None, target)
    assert target.read_bytes() == TEXT
    assert target.stat().st_mode & 0o777 == 0o600
    with pytest.raises(ConflictError):
        gate(world).write_exact(task, 1, target)
    assert target.read_bytes() == TEXT


def test_inbox_lists_ids_and_statuses_only(world: MemoryWorld) -> None:
    task = awaiting(world)
    gate(world).show(task)
    entries = gate(world).inbox()
    assert [(e.task_id, e.kind, e.status) for e in entries] == [
        (task, "draft", "Verified · awaiting your approval")
    ]
    assert entries[0].request_id is not None and entries[0].expires_at is not None
    assert "synthetic draft" not in repr(entries)
    assert gate(world, "someone-else").inbox() == ()


def owner_config(layout: Layout) -> str:
    return layout.config_text().replace(
        "schema_version = 1\n", 'schema_version = 1\nowner_id = "owner"\n'
    )


def run(layout: Layout, *arguments: str) -> int:
    config = str(layout.config / "talos.toml")
    return main([*arguments, "--config", config], env={}, package_dir=layout.package)


def test_cli_draft_show_and_approve(layout: Layout, capsys: pytest.CaptureFixture[str]) -> None:
    layout.write_config(owner_config(layout))
    memory = open_memory(layout.state)
    task = awaiting(world_of(layout, memory))
    memory.close()
    assert run(layout, "draft", "show", task) == 0
    out = capsys.readouterr().out
    memory = open_memory(layout.state)
    request_id, digest = memory.database.query("SELECT request_id, digest FROM review_requests")[0]
    memory.close()
    assert str(request_id) in out
    assert run(layout, "review", "inbox") == 0
    assert str(task) in capsys.readouterr().out
    assert run(layout, "draft", "approve", str(request_id), str(digest)[:12]) == 0
    assert "approved" in capsys.readouterr().out
    assert run(layout, "draft", "approve", str(request_id), str(digest)[:12]) == 1
    assert "the review request is approved" in capsys.readouterr().err


def test_cli_reject_and_override(layout: Layout, capsys: pytest.CaptureFixture[str]) -> None:
    layout.write_config(owner_config(layout))
    memory = open_memory(layout.state)
    task = failed(world_of(layout, memory))
    memory.close()
    assert run(layout, "draft", "show", task) == 0
    capsys.readouterr()
    memory = open_memory(layout.state)
    request_id, digest = memory.database.query("SELECT request_id, digest FROM review_requests")[0]
    memory.close()
    code = str(digest)[:12]
    assert run(layout, "draft", "approve", str(request_id), code) == 1
    assert "--override-review" in capsys.readouterr().err
    assert run(layout, "draft", "approve", str(request_id), code, "--override-review") == 0
    assert "review overridden" in capsys.readouterr().out


@pytest.mark.parametrize(
    "arguments",
    [
        ("draft", "show", "a" * 32),
        ("draft", "diff", "a" * 32),
        ("draft", "approve", "a" * 32, "0" * 12),
        ("draft", "reject", "a" * 32, "0" * 12),
        ("review", "inbox"),
    ],
)
def test_gate_commands_refuse_without_owner_id(
    layout: Layout, capsys: pytest.CaptureFixture[str], arguments: tuple[str, ...]
) -> None:
    layout.write_config()
    assert run(layout, *arguments) == 1
    assert "owner_id" in capsys.readouterr().err


def test_cli_workspace_repair_makes_an_older_repository_private(
    layout: Layout, capsys: pytest.CaptureFixture[str]
) -> None:
    from talos.gate.workspace import GitRunner, Workspace, find_git

    git = find_git()
    if git is None:
        pytest.skip("no git executable on this host")
    layout.write_config(owner_config(layout))
    memory = open_memory(layout.state)
    world = world_of(layout, memory)
    task = awaiting(world)
    service = GateService(
        memory, world.clock, "owner", Workspace(layout.state / "workspace", GitRunner(git))
    )
    goal = str(memory.database.query("SELECT goal_id FROM tasks WHERE task_id = ?", (task,))[0][0])
    service.authorize(goal)
    directory = service.checkout(task).parent
    memory.close()
    for path in [directory, *directory.rglob("*")]:
        path.chmod(0o755 if path.is_dir() else 0o644)
    assert run(layout, "workspace", "repair", goal) == 0
    assert "made" in capsys.readouterr().out
    assert not [p for p in [directory, *directory.rglob("*")] if p.lstat().st_mode & 0o077]
