"""Git in the draft workspace never reads the user's Git configuration or environment, and
nothing it records carries draft text or personal identity (R1, R4)."""

from collections.abc import Iterator
from pathlib import Path

import pytest

from talos.gate.service import GateService
from talos.gate.workspace import GitRunner, Workspace, find_git
from talos.memory.recovery import Memory
from tests.memory_world import MemoryWorld, memory_world
from tests.scheduling_world import finish_with_draft, goal_of, planned, store_plan
from tests.unit.test_workspace import git_out

GIT = find_git()
pytestmark = pytest.mark.skipif(GIT is None, reason="no git executable on this host")
IDENTITY = "synthetic-identity-marker-73"


@pytest.fixture
def world(tmp_path: Path) -> Iterator[MemoryWorld]:
    with memory_world(tmp_path / "state") as built:
        yield built


def test_user_git_configuration_and_environment_are_ignored(
    world: MemoryWorld, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert GIT is not None
    home = tmp_path / "home"
    hooks = home / "hooks"
    hooks.mkdir(parents=True)
    marker = tmp_path / "user-hook-ran"
    for name in ("pre-commit", "reference-transaction"):
        (hooks / name).write_text(f"#!/bin/sh\ntouch {marker}\n")
        (hooks / name).chmod(0o755)
    config = home / ".gitconfig"
    config.write_text(
        f"[user]\n\tname = {IDENTITY}\n\temail = {IDENTITY}@example.invalid\n"
        f"[core]\n\thooksPath = {hooks}\n"
    )
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
    monkeypatch.setenv("GIT_AUTHOR_NAME", IDENTITY)
    monkeypatch.setenv("GIT_DIR", str(tmp_path / "elsewhere"))
    task = store_plan(world, planned("w"))["w"]
    finish_with_draft(world, task, b"synthetic text\n")
    memory = Memory(world.database, world.content, world.records, world.grants, world.journal)
    service = GateService(
        memory, world.clock, "owner", Workspace(world.state / "workspace", GitRunner(GIT))
    )
    service.authorize(goal_of(world, task))
    path = service.checkout(task)
    log = git_out(path.parent, "log", "--format=%an %ae %cn %ce %B")
    assert IDENTITY not in log and "TALOS talos@localhost" in log
    assert not marker.exists()
    assert not (tmp_path / "elsewhere").exists()
    assert list((world.state / "workspace" / ".home").iterdir()) == []
