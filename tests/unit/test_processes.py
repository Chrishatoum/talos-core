"""The operating system behaviour the cleanup design relies on."""

import contextlib
import os
import signal
import subprocess
import sys
import time
from collections.abc import Iterator

import pytest

from talos.forge.processes import GroupState, probe_group, signal_group, wait_until_gone
from talos.forge.watch import Watcher

SLEEP = "import time; time.sleep(60)"


def spawn(code: str = SLEEP) -> "subprocess.Popen[bytes]":
    return subprocess.Popen([sys.executable, "-I", "-S", "-c", code], process_group=0)


@pytest.fixture
def control() -> Iterator[tuple[int, int]]:
    read, write = os.pipe()
    yield read, write
    for descriptor in (read, write):
        with contextlib.suppress(OSError):
            os.close(descriptor)


@pytest.fixture
def children() -> "Iterator[list[subprocess.Popen[bytes]]]":
    started: list[subprocess.Popen[bytes]] = []
    yield started
    for child in started:
        if child.returncode is None:
            child.kill()
            child.wait(5)


def until(condition: object, timeout: float = 5.0) -> bool:
    assert callable(condition)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.01)
    return bool(condition())


def test_exit_is_reported_before_the_process_is_collected(
    control: tuple[int, int], children: "list[subprocess.Popen[bytes]]"
) -> None:
    child = spawn("raise SystemExit(7)")
    children.append(child)
    watcher = Watcher(child.pid, control[0])
    try:
        assert watcher.wait_exit(5)
        pid, status = os.waitpid(child.pid, os.WNOHANG)
        assert pid == child.pid
        assert os.waitstatus_to_exitcode(status) == 7
        child.returncode = 7
    finally:
        watcher.close()


def test_watching_an_already_exited_uncollected_process(
    control: tuple[int, int], children: "list[subprocess.Popen[bytes]]"
) -> None:
    child = spawn("pass")
    children.append(child)
    first = Watcher(child.pid, control[0])
    assert first.wait_exit(5)
    first.close()
    late = Watcher(child.pid, control[0])
    try:
        assert late.wait_exit(0)
        assert late.wait_exit(0)  # remembered
    finally:
        late.close()


def test_running_program_has_not_exited(
    control: tuple[int, int], children: "list[subprocess.Popen[bytes]]"
) -> None:
    child = spawn()
    children.append(child)
    watcher = Watcher(child.pid, control[0])
    try:
        assert not watcher.wait_exit(0.05)
        assert watcher.wait_either(0.05) == (False, False)
    finally:
        watcher.close()


def test_control_close_is_reported(
    control: tuple[int, int], children: "list[subprocess.Popen[bytes]]"
) -> None:
    child = spawn()
    children.append(child)
    watcher = Watcher(child.pid, control[0])
    try:
        os.close(control[1])
        assert watcher.wait_either(5) == (False, True)
        assert not watcher.wait_exit(0.05)  # the closed pipe does not look like an exit
    finally:
        watcher.close()


def test_running_group_is_present(children: "list[subprocess.Popen[bytes]]") -> None:
    child = spawn()
    children.append(child)
    assert probe_group(child.pid) is GroupState.PRESENT


def test_collected_empty_group_is_gone(children: "list[subprocess.Popen[bytes]]") -> None:
    child = spawn("pass")
    children.append(child)
    child.wait(5)
    assert probe_group(child.pid) is GroupState.GONE
    assert wait_until_gone(child.pid, 1)


def test_uncollected_leader_is_not_gone(
    control: tuple[int, int], children: "list[subprocess.Popen[bytes]]"
) -> None:
    child = spawn("pass")
    children.append(child)
    watcher = Watcher(child.pid, control[0])
    assert watcher.wait_exit(5)
    watcher.close()
    assert probe_group(child.pid) is not GroupState.GONE
    assert not wait_until_gone(child.pid, 0.05)


def test_member_outliving_its_leader_keeps_the_group_present(
    children: "list[subprocess.Popen[bytes]]",
) -> None:
    child = spawn("import os, time\nif os.fork() == 0:\n    time.sleep(60)")
    children.append(child)
    child.wait(5)
    try:
        assert probe_group(child.pid) is GroupState.PRESENT
    finally:
        signal_group(child.pid, signal.SIGKILL)
    assert until(lambda: probe_group(child.pid) is GroupState.GONE)


def test_permission_error_is_unknown(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(pgid: int, signum: int) -> None:
        raise PermissionError

    monkeypatch.setattr(os, "killpg", refuse)
    assert probe_group(99999) is GroupState.UNKNOWN
    signal_group(99999, signal.SIGKILL)  # only the probe decides


@pytest.mark.parametrize("pgid", [0, 1, -5, os.getpgrp()])
def test_dangerous_ids_are_refused(monkeypatch: pytest.MonkeyPatch, pgid: int) -> None:
    calls: list[int] = []
    monkeypatch.setattr(os, "killpg", lambda target, signum: calls.append(target))
    with pytest.raises(ValueError):
        probe_group(pgid)
    with pytest.raises(ValueError):
        signal_group(pgid, signal.SIGKILL)
    assert calls == []
