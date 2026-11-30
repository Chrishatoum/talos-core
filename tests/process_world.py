"""Specifications for the fake program, and checks that nothing is left running."""

import contextlib
import os
import signal
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from talos.forge.command import CommandSpec
from talos.forge.contract import ProviderStatus
from tests.builders import CLOUD

WORKER = Path(__file__).parent / "fakes" / "worker.py"
EXIT_STATUSES = (
    (3, ProviderStatus.RATE_LIMITED),
    (4, ProviderStatus.AUTH_ERROR),
    (5, ProviderStatus.UNAVAILABLE),
)


def fake_spec(mode: str, pid_dir: Path, **overrides: Any) -> CommandSpec:
    values: dict[str, Any] = {
        "destination_id": CLOUD.destination_id,
        "executable": sys.executable,
        "arguments": ("-I", "-S", str(WORKER), mode),
        "environment": (("FAKE_PID_DIR", str(pid_dir)),),
        "exit_statuses": EXIT_STATUSES,
    }
    return CommandSpec(**{**values, **overrides})


def until(condition: Callable[[], object], timeout: float = 10.0) -> bool:
    """Wait for something observable, with a bound. Never a fixed sleep."""
    deadline = time.monotonic() + timeout
    while not condition():
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.01)
    return True


def recorded(pid_dir: Path, name: str = "*") -> list[int]:
    found = pid_dir.glob(f"{name}.*")
    return [int(path.suffix[1:]) for path in found if path.suffix[1:].isdigit()]


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def remove(pid: int) -> None:
    """Remove a process a test deliberately left behind."""
    with contextlib.suppress(ProcessLookupError):
        os.kill(pid, signal.SIGKILL)
    assert until(lambda: not alive(pid))


def assert_nothing_left(pid_dir: Path) -> None:
    until(lambda: not any(alive(pid) for pid in recorded(pid_dir)), 2)
    leftovers = [pid for pid in recorded(pid_dir) if alive(pid)]
    for pid in leftovers:
        remove(pid)
    assert not leftovers, f"processes left running: {leftovers}"
