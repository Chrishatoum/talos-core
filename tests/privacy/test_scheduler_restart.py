"""After a crash, scheduling state is recomputed from the database and nothing is retried."""

import asyncio
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from talos.memory.recovery import open_memory
from talos.memory.scheduling import SchedulingStore
from tests.fakes.crasher import CRASHED, SCHEDULER_POINTS
from tests.layout import Layout
from tests.memory_world import FakeClock
from tests.scheduler_world import SchedulerWorld, build_scheduler

ROOT = Path(__file__).parents[2]


def crash(layout: Layout, point: str) -> None:
    done = subprocess.run(
        [sys.executable, "-m", "tests.fakes.crasher", str(layout.base), point],
        cwd=ROOT,
        capture_output=True,
        check=False,
        timeout=120,
    )
    assert done.returncode == CRASHED, done.stderr.decode()[-800:]


def by_role(layout: Layout) -> dict[str, dict[str, Any]]:
    """Reconcile as a restart does, then read every task keyed by its synthetic name."""
    memory = open_memory(layout.state, FakeClock())
    try:
        store = SchedulingStore(memory.database, memory.content, FakeClock())
        found = {}
        for (task_id,) in memory.database.query("SELECT task_id FROM tasks"):
            requirements, _ = memory.records.task_texts(str(task_id))
            facts = store.facts(str(task_id))
            found[requirements.decode().rsplit(" ", 1)[-1]] = {
                "id": str(task_id),
                "state": facts.state.value,
                "wait": None if facts.wait_reason is None else facts.wait_reason.value,
                "ready_since": facts.ready_since,
            }
        return found
    finally:
        memory.close()


def restarted(layout: Layout) -> SchedulerWorld:
    by_role(layout)  # reconcile first, as open_memory does at startup
    return build_scheduler(layout)


EXPECTED = {
    "parent-running": {
        "root": "interrupted",
        "left": "pending",
        "right": "pending",
        "child": "pending",
    },
    "cancel-requested": {
        "root": "cancelled",
        "left": "cancelled",
        "right": "cancelled",
        "child": "cancelled",
    },
    "child-waiting-approval": {
        "root": "draft_ready",
        "left": "draft_ready",
        "right": "draft_ready",
        "child": "pending",
    },
}


@pytest.mark.parametrize("point", SCHEDULER_POINTS)
def test_restart_recomputes_and_retries_nothing(layout: Layout, point: str) -> None:
    crash(layout, point)
    before = by_role(layout)
    assert {k: v["state"] for k, v in before.items()} == EXPECTED[point]
    world = restarted(layout)
    asyncio.run(world.scheduler.run_until_idle())
    after = {k: (world.state(v["id"]), world.waiting(v["id"])) for k, v in before.items()}
    assert world.cloud.calls == [] and world.local.calls == []
    if point == "parent-running":
        assert after["left"] == ("pending", ("dependency_unresolved", None))
        assert after["child"] == ("pending", ("dependencies", None))
    if point == "child-waiting-approval":
        assert after["child"] == ("pending", ("awaiting_approval", "fake-cloud"))
        assert (
            world.store.facts(before["child"]["id"]).ready_since == before["child"]["ready_since"]
        )
        assert before["child"]["ready_since"] is not None
    executions = world.memory.database.query("SELECT state FROM executions WHERE state = 'calling'")
    assert executions == []


def test_cancel_requested_settles_as_cancelled_on_restart(layout: Layout) -> None:
    crash(layout, "cancel-requested")
    tasks = by_role(layout)
    world = build_scheduler(layout)
    root = tasks["root"]["id"]
    assert world.state(root) == "cancelled"
    assert world.memory.database.query(
        "SELECT state FROM executions WHERE task_id = ?", (root,)
    ) == [("interrupted",)]


def test_interrupted_waits_for_owner_then_retry_runs_once(layout: Layout) -> None:
    crash(layout, "parent-running")
    tasks = by_role(layout)
    world = build_scheduler(layout)
    asyncio.run(world.scheduler.run_until_idle())
    assert world.cloud.calls == []
    world.scheduler.retry(tasks["root"]["id"])
    asyncio.run(world.scheduler.run_until_idle())
    roots = [c for c in world.cloud.calls if c.instruction.content.endswith(b"root")]
    assert len(roots) == 1
    assert world.state(tasks["root"]["id"]) == "draft_ready"
    assert world.state(tasks["left"]["id"]) == "draft_ready"
    assert world.waiting(tasks["child"]["id"]) == ("awaiting_approval", "fake-cloud")
