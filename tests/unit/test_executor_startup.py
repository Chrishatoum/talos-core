"""A failure around starting the supervisor leaks nothing and frees nothing without evidence."""

import os
import subprocess
from typing import Any

import pytest

from talos.forge.protocol import Ending
from tests.execution_world import ExecutionWorld

PARENT_PIPES = 5


def open_descriptors() -> set[int]:
    found = set()
    for descriptor in range(256):
        try:
            os.fstat(descriptor)
        except OSError:
            continue
        found.add(descriptor)
    return found


def started_supervisors(monkeypatch: pytest.MonkeyPatch) -> list["subprocess.Popen[bytes]"]:
    started: list[subprocess.Popen[bytes]] = []
    real = subprocess.Popen

    def spy(*args: Any, **kwargs: Any) -> "subprocess.Popen[bytes]":
        process = real(*args, **kwargs)
        started.append(process)
        return process

    monkeypatch.setattr(subprocess, "Popen", spy)
    return started


@pytest.mark.parametrize("failing", range(1, PARENT_PIPES + 1))
def test_pipe_setup_failure_starts_nothing_and_leaks_nothing(
    execution: ExecutionWorld, monkeypatch: pytest.MonkeyPatch, failing: int
) -> None:
    started = started_supervisors(monkeypatch)
    real = os.set_blocking
    calls: list[int] = []

    def set_blocking(descriptor: int, blocking: bool) -> None:
        calls.append(descriptor)
        if len(calls) == failing:
            raise OSError("injected")
        real(descriptor, blocking)

    # An event loop opens descriptors of its own, so compare around a first, clean run.
    execution.run("reply")
    before = open_descriptors()
    started.clear()
    monkeypatch.setattr(os, "set_blocking", set_blocking)
    result = execution.run("reply")
    monkeypatch.setattr(os, "set_blocking", real)

    assert len(calls) >= failing, "the fault was never injected"
    assert started == [], "capacity must not be freed while a supervisor exists"
    assert result.ending is Ending.START_FAILED
    assert result.cleanup_confirmed
    assert open_descriptors() == before
    execution.assert_released()


def test_failure_after_the_supervisor_exists_is_not_treated_as_never_started(
    execution: ExecutionWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Closing the child's ends fails once a child exists; the run must still be followed."""
    real = subprocess.Popen

    def popen(*args: Any, **kwargs: Any) -> "subprocess.Popen[bytes]":
        process = real(*args, **kwargs)
        os.close(kwargs["stdin"])  # the executor's own close of it now raises
        return process

    monkeypatch.setattr(subprocess, "Popen", popen)
    result = execution.run("reply")

    assert result.ending is Ending.EXITED
    assert result.output == b"synthetic draft"
    assert result.cleanup_confirmed
    execution.assert_released()
