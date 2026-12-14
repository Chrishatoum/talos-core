"""The private per-goal workspace and its authorized Git checkpoints (R1, F4)."""

import os
import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest

from talos.errors import ConflictError, WorkspaceError
from talos.gate.service import GateService
from talos.gate.workspace import GitRunner, Workspace, find_git
from talos.memory.recovery import Memory
from tests.memory_world import MemoryWorld, memory_world
from tests.scheduling_world import finish_with_draft, goal_of, owner_version, planned, store_plan

OWNER = "owner"
GIT = find_git()
needs_git = pytest.mark.skipif(GIT is None, reason="no git executable on this host")
FIRST = b"first synthetic version\n"


@pytest.fixture
def world(tmp_path: Path) -> Iterator[MemoryWorld]:
    with memory_world(tmp_path / "state") as built:
        yield built


def workspace(
    world: MemoryWorld, git: GitRunner | None = None, *, no_git: bool = False
) -> Workspace:
    runner = None if no_git else (git or (GitRunner(GIT) if GIT else None))
    return Workspace(world.state / "workspace", runner)


def gate(world: MemoryWorld, space: Workspace | None = None) -> GateService:
    memory = Memory(world.database, world.content, world.records, world.grants, world.journal)
    return GateService(memory, world.clock, OWNER, space or workspace(world))


def drafted(world: MemoryWorld) -> str:
    task = store_plan(world, planned("w"))["w"]
    finish_with_draft(world, task, FIRST)
    return task


def git_out(directory: Path, *arguments: str) -> str:
    assert GIT is not None
    return subprocess.run(
        [str(GIT), "-C", str(directory), *arguments],
        capture_output=True,
        check=True,
        text=True,
        env={"PATH": "/usr/bin:/bin", "GIT_CONFIG_NOSYSTEM": "1", "HOME": str(directory)},
    ).stdout


def commits(world: MemoryWorld) -> int:
    return int(str(world.database.query("SELECT count(*) FROM workspace_commits")[0][0]))


def test_unauthorized_goal_gets_files_but_no_git(world: MemoryWorld) -> None:
    task = drafted(world)
    path = gate(world).checkout(task)
    assert path.read_bytes() == FIRST
    assert path == world.state / "workspace" / goal_of(world, task) / f"{task}.md"
    assert path.stat().st_mode & 0o777 == 0o600
    assert not (path.parent / ".git").exists()
    assert commits(world) == 0


@needs_git
def test_checkout_commits_every_version_in_order(world: MemoryWorld) -> None:
    task = drafted(world)
    owner_version(world, task, b"second\n")
    owner_version(world, task, b"third\n")
    service = gate(world)
    service.authorize(goal_of(world, task))
    path = service.checkout(task)
    log = git_out(path.parent, "log", "--reverse", "--format=%s|%an|%ae|%cn")
    lines = log.strip().splitlines()
    assert len(lines) == 3
    assert [line.split("|")[0].split()[2] for line in lines] == ["v1", "v2", "v3"]
    assert all(line.endswith("|TALOS|talos@localhost|TALOS") for line in lines)
    assert "by owner" in lines[1] and "by TALOS" in lines[0]
    assert git_out(path.parent, "show", f"main:{task}.md") == "third\n"
    assert commits(world) == 3
    service.checkout(task)
    assert commits(world) == 3


def test_checkout_refuses_to_overwrite_edits(world: MemoryWorld) -> None:
    task = drafted(world)
    path = gate(world).checkout(task)
    path.write_bytes(b"my unsaved edit\n")
    with pytest.raises(ConflictError):
        gate(world).checkout(task)
    assert path.read_bytes() == b"my unsaved edit\n"
    gate(world).checkout(task, discard_edits=True)
    assert path.read_bytes() == FIRST


def test_existing_file_without_a_checkout_is_treated_as_edits(world: MemoryWorld) -> None:
    task = drafted(world)
    path = world.state / "workspace" / goal_of(world, task) / f"{task}.md"
    path.parent.mkdir(parents=True, mode=0o700)
    path.write_bytes(b"something of mine\n")
    with pytest.raises(ConflictError):
        gate(world).checkout(task)
    assert path.read_bytes() == b"something of mine\n"


@needs_git
def test_only_the_written_file_is_committed(world: MemoryWorld) -> None:
    task = drafted(world)
    service = gate(world)
    service.authorize(goal_of(world, task))
    path = service.checkout(task)
    (path.parent / "notes.txt").write_text("owner notes")
    owner_version(world, task, b"second\n")
    service.checkout(task)
    assert git_out(path.parent, "ls-tree", "--name-only", "main").split() == [f"{task}.md"]
    assert "?? notes.txt" in git_out(path.parent, "status", "--porcelain")


@needs_git
@pytest.mark.parametrize(
    "setup",
    [
        ("config", "remote.origin.url", "https://example.invalid/x.git"),
        ("config", "filter.x.clean", "cat"),
        ("config", "include.path", "/dev/null"),
        ("config", "includeIf.gitdir:/.path", "/dev/null"),
        ("config", "diff.x.textconv", "cat"),
        ("attributes",),
    ],
)
def test_refuses_remote_filter_include_and_gitattributes(
    world: MemoryWorld, setup: tuple[str, ...]
) -> None:
    task = drafted(world)
    service = gate(world)
    goal = goal_of(world, task)
    service.authorize(goal)
    directory = world.state / "workspace" / goal
    if setup[0] == "config":
        git_out(directory, "config", "--local", setup[1], setup[2])
    else:
        (directory / ".gitattributes").write_text("*.md filter=x\n")
    with pytest.raises(WorkspaceError):
        service.checkout(task)
    assert commits(world) == 0
    assert (
        subprocess.run(
            [str(GIT), "-C", str(directory), "rev-parse", "--verify", "-q", "refs/heads/main"],
            capture_output=True,
            env={"PATH": "/usr/bin:/bin", "GIT_CONFIG_NOSYSTEM": "1", "HOME": str(directory)},
        ).returncode
        != 0
    )


@needs_git
def test_hooks_never_run(world: MemoryWorld, tmp_path: Path) -> None:
    task = drafted(world)
    service = gate(world)
    service.authorize(goal_of(world, task))
    directory = world.state / "workspace" / goal_of(world, task)
    marker = tmp_path / "hook-ran"
    for name in ("pre-commit", "post-commit", "reference-transaction", "post-index-change"):
        hook = directory / ".git" / "hooks" / name
        hook.write_text(f"#!/bin/sh\ntouch {marker}\n")
        hook.chmod(0o755)
    service.checkout(task)
    assert commits(world) == 1
    assert not marker.exists()


def test_symlinked_goal_directory_is_refused(world: MemoryWorld, tmp_path: Path) -> None:
    task = drafted(world)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    root = world.state / "workspace"
    root.mkdir(mode=0o700)
    (root / goal_of(world, task)).symlink_to(elsewhere)
    with pytest.raises(WorkspaceError):
        gate(world).checkout(task)
    assert list(elsewhere.iterdir()) == []


def test_symlinked_draft_file_is_refused(world: MemoryWorld, tmp_path: Path) -> None:
    task = drafted(world)
    target = tmp_path / "target"
    target.write_bytes(b"outside")
    directory = world.state / "workspace" / goal_of(world, task)
    directory.mkdir(parents=True, mode=0o700)
    (directory / f"{task}.md").symlink_to(target)
    with pytest.raises(WorkspaceError):
        gate(world).checkout(task, discard_edits=True)
    assert target.read_bytes() == b"outside"


def test_workspace_paths_need_ids() -> None:
    space = Workspace(Path("/nonexistent/workspace"), None)
    for bad in ("../x", "a" * 31, "A" * 32, "a" * 31 + "/"):
        with pytest.raises(WorkspaceError):
            space.goal_dir(bad)


def test_no_git_still_writes_files(world: MemoryWorld) -> None:
    task = drafted(world)
    service = gate(world, workspace(world, no_git=True))
    with pytest.raises(WorkspaceError):
        service.authorize(goal_of(world, task))
    assert service.checkout(task).read_bytes() == FIRST


@needs_git
def test_revoke_stops_commits_and_keeps_history(world: MemoryWorld) -> None:
    task = drafted(world)
    service = gate(world)
    goal = goal_of(world, task)
    service.authorize(goal)
    path = service.checkout(task)
    service.revoke(goal)
    owner_version(world, task, b"second\n")
    service.checkout(task)
    assert commits(world) == 1
    assert len(git_out(path.parent, "log", "--format=%H").split()) == 1
    with pytest.raises(WorkspaceError):
        service.sync(goal)


def test_workspace_delete_needs_matching_confirmation(world: MemoryWorld) -> None:
    task = drafted(world)
    service = gate(world)
    goal = goal_of(world, task)
    path = service.checkout(task)
    with pytest.raises(ConflictError):
        service.delete_workspace(goal, "wrong")
    assert path.exists()
    service.delete_workspace(goal, goal)
    assert not path.parent.exists()
    assert world.database.query(
        "SELECT count(*) FROM workspace_goals WHERE goal_id=?", (goal,)
    ) == [(0,)]


def test_workspace_delete_records_intent_before_removal(
    world: MemoryWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    task = drafted(world)
    goal = goal_of(world, task)
    service = gate(world)
    path = service.checkout(task)
    original = Workspace.remove_goal_dir

    def fail_after_recording(self: Workspace, goal_id: str) -> None:
        raise WorkspaceError("removal failed")

    monkeypatch.setattr(Workspace, "remove_goal_dir", fail_after_recording)
    with pytest.raises(WorkspaceError):
        service.delete_workspace(goal, goal)
    assert path.exists()
    assert world.database.query(
        "SELECT goal_id FROM workspace_cleanups WHERE goal_id=?", (goal,)
    ) == [(goal,)]
    monkeypatch.setattr(Workspace, "remove_goal_dir", original)
    service.delete_workspace(goal, goal)
    assert not path.parent.exists()


def test_workspace_delete_refuses_paths_outside_the_root(world: MemoryWorld) -> None:
    task = drafted(world)
    goal = goal_of(world, task)
    space = workspace(world)
    outside = world.state / "workspace" / goal
    outside.mkdir(parents=True)
    (outside / "marker").write_text("keep")
    with pytest.raises(WorkspaceError):
        space.remove_goal_dir("../" + goal)
    assert (outside / "marker").exists()


@needs_git
def test_commit_messages_and_rows_hold_no_draft_text(world: MemoryWorld) -> None:
    task = drafted(world)
    service = gate(world)
    service.authorize(goal_of(world, task))
    path = service.checkout(task)
    log = git_out(path.parent, "log", "--format=%B%an%ae%cn%ce")
    assert "synthetic" not in log
    rows = world.database.query("SELECT * FROM workspace_commits")
    assert "synthetic" not in repr(rows)


@needs_git
def test_commit_never_touches_the_working_file_or_index(world: MemoryWorld) -> None:
    task = drafted(world)
    service = gate(world)
    service.authorize(goal_of(world, task))
    path = service.checkout(task)
    directory = path.parent
    (directory / "staged.txt").write_text("staged by the owner")
    git_out(directory, "add", "staged.txt")
    index_before = (directory / ".git" / "index").read_bytes()
    path.write_bytes(b"edited in the editor\n")
    owner_version(world, task, b"stored second\n")
    assert service.sync(goal_of(world, task)) == 1
    assert path.read_bytes() == b"edited in the editor\n"
    assert (directory / ".git" / "index").read_bytes() == index_before
    assert git_out(directory, "show", f"main:{task}.md") == "stored second\n"
    assert git_out(directory, "ls-tree", "--name-only", "main").split() == [f"{task}.md"]


class FailingOnce(GitRunner):
    def __init__(self, executable: Path) -> None:
        super().__init__(executable)
        self.failed = False

    def _run(self, directory: Path, arguments: list[str], **kwargs):  # type: ignore[no-untyped-def]
        if arguments[0] == "update-ref" and not self.failed:
            self.failed = True
            raise WorkspaceError("git update-ref failed")
        return super()._run(directory, arguments, **kwargs)


@needs_git
def test_failed_checkpoint_is_retried_by_sync_without_a_new_version(world: MemoryWorld) -> None:
    assert GIT is not None
    task = drafted(world)
    goal = goal_of(world, task)
    flaky = gate(world, workspace(world, FailingOnce(GIT)))
    flaky.authorize(goal)
    executions = world.database.query("SELECT count(*) FROM executions")
    with pytest.raises(WorkspaceError):
        flaky.sync(goal)
    assert commits(world) == 0
    assert flaky.sync(goal) == 1
    assert commits(world) == 1
    assert world.database.query("SELECT count(*) FROM executions") == executions
    assert git_out(world.state / "workspace" / goal, "show", f"main:{task}.md") == FIRST.decode()


@needs_git
def test_cli_workspace_and_checkout(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    from talos.memory.recovery import open_memory
    from tests.layout import make_layout
    from tests.unit.test_gate_service import owner_config, run
    from tests.unit.test_task_commands import world_of

    layout = make_layout(tmp_path / "install")
    layout.write_config(owner_config(layout))
    memory = open_memory(layout.state)
    world = world_of(layout, memory)
    task = drafted(world)
    goal = goal_of(world, task)
    memory.close()
    assert run(layout, "workspace", "authorize", goal) == 0
    assert run(layout, "draft", "checkout", task) == 0
    assert "wrote" in capsys.readouterr().out
    assert run(layout, "workspace", "sync", goal) == 0
    assert "committed 0" in capsys.readouterr().out
    assert run(layout, "workspace", "revoke", goal) == 0
    path = layout.state / "workspace" / goal / f"{task}.md"
    path.write_bytes(b"edited\n")
    assert run(layout, "draft", "checkout", task) == 1
    assert "--discard-edits" in capsys.readouterr().err
    assert run(layout, "draft", "checkout", task, "--discard-edits") == 0
    assert path.read_bytes() == FIRST


# -- owner-only files (Phase 8 integration) ---------------------------------------------------


def shared_entries(root: Path) -> list[str]:
    return [
        f"{path.relative_to(root)} {oct(path.lstat().st_mode & 0o777)}"
        for path in [root, *root.rglob("*")]
        if path.lstat().st_mode & 0o077
    ]


def checkpointed(world: MemoryWorld) -> tuple[GateService, str, Path]:
    task = drafted(world)
    owner_version(world, task, b"second\n")
    service = gate(world)
    service.authorize(goal_of(world, task))
    path = service.checkout(task)
    return service, task, path.parent


def history(directory: Path) -> tuple[str, str]:
    return git_out(directory, "log", "--format=%H %s", "main"), git_out(
        directory, "ls-tree", "-r", "main"
    )


@needs_git
def test_git_writes_only_owner_private_files(world: MemoryWorld) -> None:
    import os

    previous = os.umask(0o022)  # a typical login umask: git must not inherit it
    try:
        checkpointed(world)
    finally:
        os.umask(previous)
    assert shared_entries(world.state / "workspace") == []


@needs_git
def test_the_git_umask_leaves_the_process_umask_alone(world: MemoryWorld) -> None:
    import os

    previous = os.umask(0o022)
    try:
        checkpointed(world)
        assert os.umask(0o022) == 0o022
    finally:
        os.umask(previous)


def loosen(directory: Path) -> None:
    """What a repository created before the fix looks like."""
    for path in [directory, *directory.rglob("*")]:
        path.chmod(0o755 if path.is_dir() else 0o644)


@needs_git
def test_repair_makes_an_older_repository_private_and_keeps_history(world: MemoryWorld) -> None:
    service, task, directory = checkpointed(world)
    loosen(directory / ".git")
    before = history(directory)
    draft = (directory / f"{task}.md").read_bytes()
    goal = goal_of(world, task)
    changed = service.repair_workspace(goal)
    assert changed > 0
    assert shared_entries(world.state / "workspace") == []
    assert history(directory) == before
    assert (directory / f"{task}.md").read_bytes() == draft
    assert service.repair_workspace(goal) == 0
    service.checkout(task)  # still a usable repository


@needs_git
def test_repair_refuses_a_link_and_changes_nothing(world: MemoryWorld, tmp_path: Path) -> None:
    service, task, directory = checkpointed(world)
    loosen(directory / ".git")
    outside = tmp_path / "outside"
    outside.write_text("synthetic")
    outside.chmod(0o644)
    (directory / ".git" / "link").symlink_to(outside)
    with pytest.raises(WorkspaceError, match="link"):
        service.repair_workspace(goal_of(world, task))
    assert (directory / ".git" / "config").stat().st_mode & 0o777 == 0o644
    assert outside.stat().st_mode & 0o777 == 0o644


def test_repair_refuses_a_hard_link_and_changes_nothing(world: MemoryWorld, tmp_path: Path) -> None:
    service, task, directory = checkpointed(world)
    loosen(directory / ".git")
    outside = tmp_path / "outside"
    os.link(directory / ".git" / "config", outside)  # the same inode, outside the goal
    with pytest.raises(WorkspaceError, match="hard link"):
        service.repair_workspace(goal_of(world, task))
    assert outside.stat().st_mode & 0o777 == 0o644


@needs_git
def test_git_refuses_shared_repository(world: MemoryWorld) -> None:
    _, _, directory = checkpointed(world)
    assert GIT is not None
    with (directory / ".git" / "config").open("a") as config:
        config.write("\n[core]\nsharedRepository = group\n")
    with pytest.raises(WorkspaceError, match="shared"):
        GitRunner(GIT).require_safe(directory)


@needs_git
def test_repair_refuses_nested_mount(world: MemoryWorld, monkeypatch: pytest.MonkeyPatch) -> None:
    service, task, directory = checkpointed(world)
    loosen(directory / ".git")
    mounted = directory / ".git" / "objects"
    monkeypatch.setattr(Path, "is_mount", lambda path: path == mounted)
    with pytest.raises(WorkspaceError, match="mount"):
        service.repair_workspace(goal_of(world, task))
    assert (directory / ".git" / "config").stat().st_mode & 0o777 == 0o644
