"""A crash anywhere in review keeps the round, repeats no call and starts at most one revision
per recorded failure (D-047, D-049). A real process is killed; synthetic data only."""

import asyncio
import json
import subprocess
import sys
from pathlib import Path

import pytest

from talos.forge.contract import ProviderRequest
from talos.memory.recovery import open_memory
from talos.models import Purpose
from tests.fakes.crasher import CRASHED
from tests.layout import Layout
from tests.memory_world import FakeClock
from tests.scheduler_world import REVIEW_TABLE, SchedulerWorld, build_scheduler, reviewing

ROOT = Path(__file__).parents[2]
PASS = json.dumps(
    {"verdict": "pass", "criteria": [{"id": "c1", "result": "pass"}], "corrections": ""}
).encode()


def crash(layout: Layout, point: str) -> None:
    done = subprocess.run(
        [sys.executable, "-m", "tests.fakes.crasher", str(layout.base), point],
        cwd=ROOT,
        capture_output=True,
        check=False,
        timeout=120,
    )
    assert done.returncode == CRASHED, done.stderr.decode()[-800:]


def restarted(layout: Layout) -> SchedulerWorld:
    open_memory(layout.state, FakeClock()).close()  # reconcile, as startup does
    passing = reviewing(lambda request: PASS)
    return build_scheduler(
        layout, table=REVIEW_TABLE, cloud=passing, cloud_2=passing, local=passing
    )


def writer_row(world: SchedulerWorld) -> tuple[object, ...]:
    rows = world.memory.database.query(
        "SELECT task_id, state, acceptance, revision_round FROM tasks WHERE kind = 'work'"
    )
    assert len(rows) == 1
    return rows[0]


def count(world: SchedulerWorld, sql: str) -> int:
    return int(str(world.memory.database.query(sql)[0][0]))


def calls(world: SchedulerWorld) -> list[ProviderRequest]:
    return world.cloud.calls + world.cloud_2.calls + world.local.calls


def run(world: SchedulerWorld) -> None:
    asyncio.run(world.scheduler.run_until_idle())


def test_crash_while_review_runs_ends_incomplete_after_restart(layout: Layout) -> None:
    crash(layout, "review-running")
    world = restarted(layout)
    run(world)
    assert calls(world) == []
    assert writer_row(world)[1:] == ("draft_ready", "review_incomplete", 0)
    assert world.memory.database.query("SELECT state FROM tasks WHERE kind = 'review'") == [
        ("interrupted",)
    ]
    assert count(world, "SELECT COUNT(*) FROM executions") == 2
    assert count(world, "SELECT COUNT(*) FROM revisions") == 0
    assert world.memory.database.query("SELECT outcome FROM review_replies") == [("no_reply",)]


def test_crash_while_revision_runs_keeps_the_round(layout: Layout) -> None:
    crash(layout, "revision-running")
    world = restarted(layout)
    run(world)
    assert calls(world) == []
    task_id, state, _, round_ = writer_row(world)
    assert (state, round_) == ("interrupted", 1)
    assert count(world, "SELECT COUNT(*) FROM revisions") == 1
    # The owner's retry reruns the same revision: no round is spent, none is added.
    world.scheduler.retry(str(task_id))
    run(world)
    writes = [r for r in calls(world) if r.purpose is not Purpose.REVIEW]
    assert len(writes) == 1
    assert writer_row(world)[1:] == ("draft_ready", "accepted", 1)
    assert count(world, "SELECT COUNT(*) FROM revisions") == 1
    # Round 1 was failed by c, which wrote corrections; only a may review round 2.
    assert [r.purpose for r in world.local.calls] == [Purpose.REVIEW]


@pytest.mark.parametrize("repeat", range(10))
@pytest.mark.parametrize("point", ["verdict-before-commit", "verdict-after-commit"])
def test_restart_after_verdict_before_revision_starts_one_revision(
    layout: Layout, point: str, repeat: int
) -> None:
    crash(layout, point)
    world = restarted(layout)
    # The verdict and its revision became durable together, or neither did (D-049).
    recorded = 1 if point == "verdict-after-commit" else 0
    assert count(world, "SELECT COUNT(*) FROM verifications WHERE verdict = 'fail'") == recorded
    assert count(world, "SELECT COUNT(*) FROM revisions") == recorded
    run(world)
    writes = [r for r in calls(world) if r.purpose is not Purpose.REVIEW]
    assert len(writes) == 1  # the one revision, never two
    assert writer_row(world)[1:] == ("draft_ready", "accepted", 1)
    assert count(world, "SELECT COUNT(*) FROM revisions") == 1
    assert count(world, "SELECT COUNT(*) FROM verifications WHERE verdict = 'fail'") == 1
    assert world.cloud_2.calls == []  # the failed review is never asked again
