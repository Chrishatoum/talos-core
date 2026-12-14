"""After a crash TALOS says what finished and what was interrupted, and runs nothing again."""

import asyncio
import hashlib
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from talos.errors import StateError
from talos.forge.contract import ProviderReply
from talos.memory.recovery import damaged_content, open_memory, reconcile
from talos.models import Classification
from tests.builders import CLOUD, item, standing
from tests.dispatch_world import build, make_request
from tests.fakes.crasher import CALLED, CRASHED, POINTS
from tests.fakes.provider import raising
from tests.layout import Layout
from tests.memory_world import CRITERIA, GOAL_TEXT, REQUIREMENTS, make_goal, make_task, memory_world

ROOT = Path(__file__).parents[2]
DRAFT = hashlib.sha256(b"synthetic draft").hexdigest()


def crash(layout: Layout, point: str) -> None:
    done = subprocess.run(
        [sys.executable, "-m", "tests.fakes.crasher", str(layout.base), point],
        cwd=ROOT,
        capture_output=True,
        check=False,
        timeout=120,
    )
    assert done.returncode == CRASHED, done.stderr.decode()[-500:]


def snapshot(layout: Layout) -> dict[str, Any]:
    memory = open_memory(layout.state)
    try:
        query = memory.database.query
        return {
            "executions": query("SELECT state, status FROM executions"),
            "tasks": query("SELECT state FROM tasks"),
            "grants": query("SELECT state FROM grants"),
            "decisions": query("SELECT allowed FROM decisions"),
            "artifacts": query("SELECT count(*) FROM artifacts"),
            "files": memory.content.digests(),
            "called": (layout.base / CALLED).exists(),
        }
    finally:
        memory.close()


EXPECTED: dict[str, dict[str, Any]] = {
    "before-begin-commit": {
        "executions": [],
        "tasks": [("pending",)],
        "grants": [("usable",)],
        "decisions": [],
        "artifacts": [(0,)],
        "called": False,
        "draft": False,
    },
    "after-begin-commit": {
        "executions": [("interrupted", None)],
        "tasks": [("interrupted",)],
        "grants": [("spent",)],
        "decisions": [(1,)],
        "artifacts": [(0,)],
        "called": False,
        "draft": False,
    },
    "in-provider": {
        "executions": [("interrupted", None)],
        "tasks": [("interrupted",)],
        "grants": [("spent",)],
        "decisions": [(1,)],
        "artifacts": [(0,)],
        "called": True,
        "draft": False,
    },
    "after-draft-file": {
        "executions": [("interrupted", None)],
        "tasks": [("interrupted",)],
        "grants": [("spent",)],
        "decisions": [(1,)],
        "artifacts": [(0,)],
        "called": True,
        "draft": False,  # the orphan file is removed at startup
    },
    "after-finish-commit": {
        "executions": [("finished", "success")],
        "tasks": [("draft_ready",)],
        "grants": [("spent",)],
        "decisions": [(1,)],
        "artifacts": [(1,)],
        "called": True,
        "draft": True,
    },
}


@pytest.mark.parametrize("point", POINTS)
def test_state_after_a_crash(layout: Layout, point: str) -> None:
    crash(layout, point)
    if point == "after-draft-file":
        assert DRAFT in {p.name for p in (layout.state / "memory" / "content").iterdir()}
    found = snapshot(layout)
    expected = dict(EXPECTED[point])
    draft = expected.pop("draft")
    assert (DRAFT in found.pop("files")) is draft
    assert found == expected


def test_reconcile_twice(layout: Layout) -> None:
    crash(layout, "in-provider")
    first = snapshot(layout)
    assert snapshot(layout) == first
    memory = open_memory(layout.state)
    try:
        assert reconcile(memory.database, memory.records._clock) == 0
    finally:
        memory.close()


def test_nothing_is_called_or_marked_successful_on_restart(layout: Layout) -> None:
    crash(layout, "in-provider")
    (layout.base / CALLED).unlink()
    memory = open_memory(layout.state)
    try:
        task_id = str(memory.database.query("SELECT task_id FROM tasks")[0][0])
        with pytest.raises(StateError):
            memory.journal.begin(task_id, CLOUD.destination_id, lambda: pytest.fail("decided"))
        assert memory.database.query("SELECT state FROM tasks") == [("interrupted",)]
        assert memory.database.query("SELECT count(*) FROM artifacts") == [(0,)]
        assert [u.state.value for u in memory.records.unfinished()] == ["interrupted"]
    finally:
        memory.close()
    assert not (layout.base / CALLED).exists()


def test_pending_workspace_cleanup_runs_before_memory_is_returned(tmp_path: Path) -> None:
    state = tmp_path / "state"
    goal = "a" * 32
    with memory_world(state) as world:
        with world.database.transaction():
            world.database.execute(
                "INSERT INTO workspace_cleanups (goal_id, requested_at) VALUES (?, ?)",
                (goal, "2026-12-13T18:00:00+00:00"),
            )
        directory = state / "workspace" / goal
        (directory / ".git").mkdir(parents=True)
        (directory / "marker").write_text("private")

    cleaned: list[str] = []
    from talos.gate.workspace import Workspace

    def remove(goal_id: str) -> None:
        cleaned.append(goal_id)
        Workspace(state / "workspace", None).remove_goal_dir(goal_id)

    memory = open_memory(state, cleanup=remove)
    try:
        assert cleaned == [goal]
        assert not directory.exists()
        assert memory.database.query(
            "SELECT count(*) FROM workspace_cleanups WHERE goal_id=?", (goal,)
        ) == [(0,)]
    finally:
        memory.close()


def test_damaged_content_is_reported_and_blocks_the_task(tmp_path: Path) -> None:
    with memory_world(tmp_path / "state") as world:
        _, task = world.goal_with_task()
        digest = str(world.database.query("SELECT requirements_digest FROM tasks")[0][0])
        assert damaged_content(world.database, world.content) == ()
        (world.content._directory / digest).write_bytes(b"altered")
        assert damaged_content(world.database, world.content) == (digest,)
        with pytest.raises(StateError):
            world.journal.begin(task.task_id, "fake-cloud", lambda: pytest.fail("decided"))
    memory = open_memory(tmp_path / "state")
    try:
        assert damaged_content(memory.database, memory.content) == (digest,)
        assert (memory.content._directory / digest).exists()  # reported, never deleted
    finally:
        memory.close()


def test_removed_content_rows_have_their_files_deleted_at_startup(tmp_path: Path) -> None:
    with memory_world(tmp_path / "state") as world:
        world.goal_with_task()
        digest = str(world.database.query("SELECT text_digest FROM goals")[0][0])
        with world.database.transaction():
            world.database.execute(
                "UPDATE content SET removed_at = ? WHERE digest = ?",
                ("2026-12-04T10:00:00+00:00", digest),
            )
    memory = open_memory(tmp_path / "state")
    try:
        assert digest not in memory.content.digests()
    finally:
        memory.close()


MARKERS = {
    "goal": b"marker-goal-5d1",
    "requirements": b"marker-requirements-5d1",
    "criteria": b"marker-criteria-5d1",
    "instruction": b"marker-instruction-5d1",
    "context": b"marker-context-5d1",
    "draft": b"marker-draft-5d1",
    "error": b"marker-error-5d1",
}


def database_bytes(state: Path) -> bytes:
    found = b""
    for name in ("talos.db", "talos.db-wal", "talos.db-shm"):
        path = state / "memory" / name
        if path.exists():
            found += path.read_bytes()
    return found


def test_no_marker_text_in_database_files(layout: Layout) -> None:
    drafted = build(layout, _draft)
    context = item(Classification.INTERNAL, MARKERS["context"])
    goal = make_goal()
    drafted.memory.records.create_goal(goal, MARKERS["goal"])
    tasks = [make_task(goal.goal_id), make_task(goal.goal_id)]
    for task in tasks:
        drafted.memory.records.create_task(task, MARKERS["requirements"], MARKERS["criteria"])
    instruction = item(Classification.PUBLIC, MARKERS["instruction"])
    drafted.store.add(standing())
    request = make_request(task_id=tasks[0].task_id, instruction=instruction, context=(context,))
    first = asyncio.run(drafted.dispatcher.dispatch(request))
    assert first.output is not None
    assert first.output.content == MARKERS["draft"]
    drafted.provider._behaviour = raising(RuntimeError(MARKERS["error"].decode()))
    second = asyncio.run(
        drafted.dispatcher.dispatch(make_request(task_id=tasks[1].task_id, instruction=instruction))
    )
    assert second.status.value == "provider_error"
    during = database_bytes(layout.state)
    drafted.memory.database.close()
    after = database_bytes(layout.state)
    for name, marker in MARKERS.items():
        assert marker not in during, name
        assert marker not in after, name
    stored = b"".join(
        (layout.state / "memory" / "content" / p.name).read_bytes()
        for p in (layout.state / "memory" / "content").iterdir()
    )
    assert MARKERS["goal"] in stored and MARKERS["draft"] in stored
    assert MARKERS["error"] not in stored


async def _draft(request: Any, emit: Any) -> object:
    return ProviderReply(MARKERS["draft"].decode())


def test_reconcile_never_touches_finished_work(tmp_path: Path) -> None:
    with memory_world(tmp_path / "state") as world:
        _, task = world.goal_with_task()
        world.records.cancel_task(task.task_id)
        assert reconcile(world.database, world.clock) == 0
        assert world.database.query("SELECT state FROM tasks") == [("cancelled",)]
    assert GOAL_TEXT and REQUIREMENTS and CRITERIA
