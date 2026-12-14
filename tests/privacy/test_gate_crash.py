"""Crash boundaries for owner approval and owner-edit import."""

import subprocess
import sys
from pathlib import Path

import pytest

from talos.memory.recovery import open_memory
from tests.fakes.crasher import CRASHED
from tests.layout import Layout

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


@pytest.mark.parametrize("repeat", range(10))
@pytest.mark.parametrize("point", ["approval-before-commit", "approval-after-commit"])
def test_crash_during_approval_is_atomic(layout: Layout, point: str, repeat: int) -> None:
    crash(layout, point)
    memory = open_memory(layout.state)
    try:
        request = memory.database.query("SELECT state FROM review_requests")
        acceptance = memory.database.query("SELECT acceptance FROM tasks WHERE kind='work'")
        if point == "approval-before-commit":
            assert request == [("open",)]
            assert acceptance == [("awaiting_owner",)]
        else:
            assert request == [("approved",)]
            assert acceptance == [("accepted",)]
    finally:
        memory.close()


@pytest.mark.parametrize("repeat", range(10))
@pytest.mark.parametrize("point", ["import-before-commit", "import-after-commit"])
def test_crash_during_owner_import_is_atomic(layout: Layout, point: str, repeat: int) -> None:
    crash(layout, point)
    memory = open_memory(layout.state)
    try:
        origins = memory.database.query(
            "SELECT origin FROM executions WHERE task_id IN"
            " (SELECT task_id FROM tasks WHERE kind='work') ORDER BY attempt"
        )
        if point == "import-before-commit":
            assert origins == [("provider",)]
        else:
            assert origins == [("provider",), ("owner",)]
    finally:
        memory.close()
