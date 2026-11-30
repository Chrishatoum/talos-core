"""The supervisor, driven over its pipes as the executor will drive it."""

import contextlib
import os
import signal
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from talos.forge import processes, supervisor
from talos.forge.processes import GroupState
from talos.forge.protocol import Ending, Final, Go, Message, Prepared, Start, decode, encode
from tests.process_world import alive, fake_spec, recorded, until


def start_message(mode: str, pid_dir: Path, **changes: Any) -> Start:
    spec = fake_spec(mode, pid_dir)
    values: dict[str, Any] = {
        "executable": spec.executable,
        "arguments": spec.arguments,
        "environment": spec.environment,
        "cwd": str(pid_dir),
        "cpu_seconds": 30,
        "file_size_bytes": 1024 * 1024,
        "open_files": 64,
        "term_grace_seconds": 0.3,
        "confirm_timeout_seconds": 5.0,
    }
    return Start(**{**values, **changes})


class Supervised:
    def __init__(self) -> None:
        control_read, self.control = os.pipe()
        report_read, report_write = os.pipe()
        self.process = subprocess.Popen(
            [
                sys.executable,
                "-I",
                "-m",
                "talos.forge.supervisor",
                "--control-fd",
                str(control_read),
                "--report-fd",
                str(report_write),
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            pass_fds=(control_read, report_write),
            env={},
            start_new_session=True,
        )
        os.close(control_read)
        os.close(report_write)
        self.reports = os.fdopen(report_read, "rb")

    def send(self, message: Message) -> None:
        os.write(self.control, encode(message))

    def receive(self) -> Message:
        return decode(self.reports.readline())

    def stop(self) -> None:
        if self.control >= 0:
            os.close(self.control)
            self.control = -1

    def run(self, start: Start) -> int:
        """Send start, read the group id, release the program."""
        self.send(start)
        prepared = self.receive()
        assert isinstance(prepared, Prepared)
        self.send(Go())
        return prepared.pgid

    def final(self) -> Final:
        message = self.receive()
        assert isinstance(message, Final)
        return message

    def output(self) -> bytes:
        assert self.process.stdout is not None
        return self.process.stdout.read()  # returns only at end of file

    def close(self) -> None:
        self.stop()
        try:
            self.process.wait(15)
        finally:
            self.reports.close()
            assert self.process.stdout is not None
            self.process.stdout.close()


@pytest.fixture
def supervised(pid_dir: Path) -> Iterator[Supervised]:
    value = Supervised()
    yield value
    value.close()


def group_gone(pgid: int) -> bool:
    return processes.probe_group(pgid) is GroupState.GONE


def test_exit_is_reported_with_evidence(supervised: Supervised, pid_dir: Path) -> None:
    pgid = supervised.run(start_message("reply", pid_dir))
    assert supervised.final() == Final(Ending.EXITED, 0, None, True)
    assert supervised.output() == b"synthetic draft"
    assert supervised.process.wait(10) == 0
    assert recorded(pid_dir, "worker") == [pgid]
    assert group_gone(pgid)


def test_nonzero_exit(supervised: Supervised, pid_dir: Path) -> None:
    supervised.run(start_message("exit-4", pid_dir))
    assert supervised.final() == Final(Ending.EXITED, 4, None, True)


def test_end_of_file_before_start(supervised: Supervised) -> None:
    supervised.stop()
    assert supervised.final() == Final(Ending.NOT_STARTED, None, None, True)
    assert supervised.process.wait(10) == 0


def test_end_of_file_before_go(supervised: Supervised, pid_dir: Path) -> None:
    supervised.send(start_message("hang", pid_dir))
    prepared = supervised.receive()
    assert isinstance(prepared, Prepared)
    supervised.stop()
    assert supervised.final() == Final(Ending.NOT_STARTED, None, None, True)
    assert recorded(pid_dir) == []
    assert group_gone(prepared.pgid)


def test_nothing_runs_before_go(supervised: Supervised, pid_dir: Path) -> None:
    supervised.send(start_message("reply", pid_dir))
    assert isinstance(supervised.receive(), Prepared)
    assert not until(lambda: recorded(pid_dir), 0.3)
    supervised.send(Go())
    assert supervised.final().ending is Ending.EXITED


def test_end_of_file_while_running_stops_the_group(supervised: Supervised, pid_dir: Path) -> None:
    pgid = supervised.run(start_message("hang", pid_dir))
    assert until(lambda: recorded(pid_dir))
    supervised.stop()
    assert supervised.final() == Final(Ending.STOPPED, None, signal.SIGTERM, True)
    assert not alive(pgid)


def test_ignored_terminate_is_killed(supervised: Supervised, pid_dir: Path) -> None:
    supervised.run(start_message("ignore-term", pid_dir, term_grace_seconds=0.5))
    assert until(lambda: recorded(pid_dir))
    started = time.monotonic()
    supervised.stop()
    assert supervised.final() == Final(Ending.STOPPED, None, signal.SIGKILL, True)
    assert time.monotonic() - started >= 0.5


@pytest.mark.parametrize("mode", ["child-then-hang", "child-then-exit", "child-holds-pipe"])
def test_children_are_removed(supervised: Supervised, pid_dir: Path, mode: str) -> None:
    pgid = supervised.run(start_message(mode, pid_dir))
    assert until(lambda: recorded(pid_dir, "child"))
    if mode == "child-then-hang":
        supervised.stop()
    assert supervised.final().group_gone
    assert group_gone(pgid)
    supervised.output()  # end of file: nothing still holds the pipe
    assert until(lambda: not any(alive(pid) for pid in recorded(pid_dir)))


def test_signal_death(supervised: Supervised, pid_dir: Path) -> None:
    supervised.run(start_message("kill-self", pid_dir))
    assert supervised.final() == Final(Ending.SIGNALED, None, signal.SIGKILL, True)


def test_start_failure(supervised: Supervised, pid_dir: Path) -> None:
    start = start_message("reply", pid_dir, executable=str(pid_dir / "absent"))
    pgid = supervised.run(start)
    assert supervised.final() == Final(Ending.START_FAILED, None, None, True)
    assert group_gone(pgid)


@pytest.mark.parametrize("signum", [signal.SIGTERM, signal.SIGINT, signal.SIGHUP])
def test_terminate_to_the_supervisor_cleans_up(
    supervised: Supervised, pid_dir: Path, signum: int
) -> None:
    pgid = supervised.run(start_message("hang", pid_dir))
    assert until(lambda: recorded(pid_dir))
    supervised.process.send_signal(signum)
    assert supervised.final().ending is Ending.STOPPED
    assert group_gone(pgid)


def test_vanished_reader_still_cleans_up(supervised: Supervised, pid_dir: Path) -> None:
    pgid = supervised.run(start_message("hang", pid_dir))
    assert until(lambda: recorded(pid_dir))
    supervised.reports.close()
    supervised.stop()
    assert supervised.process.wait(15) == 0
    assert group_gone(pgid)


@pytest.mark.parametrize("line", [b"not json\n", encode(Go())])
def test_malformed_control_input_stops_without_running(
    supervised: Supervised, pid_dir: Path, line: bytes
) -> None:
    os.write(supervised.control, line)
    assert supervised.final() == Final(Ending.NOT_STARTED, None, None, True)
    assert recorded(pid_dir) == []


def test_unexpected_message_instead_of_go(supervised: Supervised, pid_dir: Path) -> None:
    start = start_message("hang", pid_dir)
    supervised.send(start)
    assert isinstance(supervised.receive(), Prepared)
    supervised.send(start)
    assert supervised.final() == Final(Ending.NOT_STARTED, None, None, True)
    assert recorded(pid_dir) == []


# In process, so that the operating system calls can be observed or replaced.


class InProcess:
    def __init__(self) -> None:
        control_read, self.control = os.pipe()
        report_read, report_write = os.pipe()
        self.devnull = os.open(os.devnull, os.O_RDWR)
        self.fds = (control_read, report_write)
        self.reports = os.fdopen(report_read, "rb")

    def supervise(self, start: Start) -> Final:
        os.write(self.control, encode(start) + encode(Go()))
        supervisor.supervise(*self.fds, streams=(self.devnull,) * 3)
        assert isinstance(decode(self.reports.readline()), Prepared)
        final = decode(self.reports.readline())
        assert isinstance(final, Final)
        return final

    def close(self) -> None:
        self.reports.close()
        for descriptor in (self.control, self.devnull, *self.fds):
            with contextlib.suppress(OSError):
                os.close(descriptor)


@pytest.fixture
def in_process() -> Iterator[InProcess]:
    value = InProcess()
    yield value
    value.close()


def test_unconfirmed_when_the_probe_never_says_gone(
    in_process: InProcess, pid_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(processes, "probe_group", lambda pgid: GroupState.UNKNOWN)
    start = start_message("reply", pid_dir, confirm_timeout_seconds=0.2)
    final = in_process.supervise(start)
    assert final.ending is Ending.EXITED
    assert not final.group_gone


def test_no_signal_after_collecting(
    in_process: InProcess, pid_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []
    real_signal = processes.signal_group
    real_wait = subprocess.Popen.wait

    def signalling(pgid: int, signum: int) -> None:
        calls.append("signal")
        real_signal(pgid, signum)

    def collecting(self: "subprocess.Popen[bytes]", timeout: float | None = None) -> int:
        calls.append("collect")
        return real_wait(self, timeout)

    monkeypatch.setattr(supervisor, "signal_group", signalling)
    monkeypatch.setattr(subprocess.Popen, "wait", collecting)
    assert in_process.supervise(start_message("child-then-exit", pid_dir)).group_gone
    assert calls == ["signal", "collect"]


def test_failure_after_collecting_sends_no_further_signal(
    in_process: InProcess, pid_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    signals: list[int] = []
    real_signal = processes.signal_group

    def signalling(pgid: int, signum: int) -> None:
        signals.append(signum)
        real_signal(pgid, signum)

    def broken(pgid: int, timeout_seconds: float) -> bool:
        raise RuntimeError("synthetic")

    monkeypatch.setattr(supervisor, "signal_group", signalling)
    monkeypatch.setattr(supervisor, "wait_until_gone", broken)
    with pytest.raises(RuntimeError):
        in_process.supervise(start_message("reply", pid_dir))
    assert signals == [signal.SIGKILL]
