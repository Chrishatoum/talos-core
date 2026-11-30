"""The stub that becomes the approved program, driven directly."""

import json
import os
import signal
import stat
import subprocess
import sys
from collections.abc import Iterator
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import pytest

from talos.forge import launcher
from talos.forge.protocol import Start, encode

WORKER = Path(__file__).parents[1] / "fakes" / "worker.py"
PLATFORM_NAMES = {"LC_CTYPE", "__CF_USER_TEXT_ENCODING"}


@dataclass
class Launched:
    process: "subprocess.Popen[bytes]"
    go: int
    status: int

    def release(self, start: Start | None) -> None:
        if start is not None:
            os.write(self.go, encode(start))
        os.close(self.go)
        self.go = -1

    def finish(self) -> tuple[int, bytes, bytes, bytes]:
        out, err = self.process.communicate(timeout=10)
        status = os.read(self.status, 10)
        return self.process.returncode, out, err, status


@pytest.fixture
def launched() -> Iterator[Launched]:
    go_read, go_write = os.pipe()
    status_read, status_write = os.pipe()
    inherited = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
    previous = {signum: signal.signal(signum, signal.SIG_IGN) for signum in inherited}
    try:
        process = subprocess.Popen(
            [sys.executable, "-I", "-S", str(launcher.__file__), str(go_read), str(status_write)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            pass_fds=(go_read, status_write),
            env={},
            process_group=0,
        )
    finally:
        for signum, handler in previous.items():
            signal.signal(signum, handler)
    os.close(go_read)
    os.close(status_write)
    value = Launched(process, go_write, status_read)
    yield value
    if process.poll() is None:
        process.kill()
        process.wait(5)
    for descriptor in (value.go, value.status):
        if descriptor >= 0:
            os.close(descriptor)


def start(tmp_path: Path, mode: str = "report", **changes: Any) -> Start:
    base = Start(
        executable=sys.executable,
        arguments=("-I", "-S", str(WORKER), mode),
        environment=(("FAKE_PID_DIR", str(tmp_path)), ("MARKER", "synthetic")),
        cwd=str(tmp_path),
        cpu_seconds=30,
        file_size_bytes=1024 * 1024,
        open_files=48,
        term_grace_seconds=1.0,
        confirm_timeout_seconds=1.0,
    )
    return replace(base, **changes)


def report(launched: Launched, tmp_path: Path) -> dict[str, Any]:
    launched.release(start(tmp_path))
    code, out, err, status = launched.finish()
    assert (code, err, status) == (0, b"", b"")
    body: dict[str, Any] = json.loads(out)
    return body


def test_closed_go_pipe_runs_nothing(launched: Launched, tmp_path: Path) -> None:
    launched.release(None)
    assert launched.finish() == (0, b"", b"", b"")
    assert list(tmp_path.iterdir()) == []


def test_incomplete_go_line_runs_nothing(launched: Launched, tmp_path: Path) -> None:
    os.write(launched.go, encode(start(tmp_path))[:-1])
    launched.release(None)
    code, out, _, _ = launched.finish()
    assert (code, out) == (0, b"")
    assert list(tmp_path.iterdir()) == []


def test_go_runs_the_program_with_the_same_process_id(launched: Launched, tmp_path: Path) -> None:
    body = report(launched, tmp_path)
    assert body["pid"] == launched.process.pid
    assert body["pgid"] == launched.process.pid
    assert (tmp_path / f"worker.{launched.process.pid}").exists()
    assert body["cwd"] == str(tmp_path)


def test_environment_is_only_what_was_given(launched: Launched, tmp_path: Path) -> None:
    environment = report(launched, tmp_path)["environment"]
    given = {"FAKE_PID_DIR", "MARKER"}
    assert given <= set(environment) <= given | PLATFORM_NAMES
    assert environment["MARKER"] == "synthetic"


def test_no_extra_descriptors(launched: Launched, tmp_path: Path) -> None:
    assert report(launched, tmp_path)["descriptors"] == [0, 1, 2]


def test_limits_are_applied(launched: Launched, tmp_path: Path) -> None:
    limits = report(launched, tmp_path)["limits"]
    assert limits["RLIMIT_CPU"] == [30, 30]
    assert limits["RLIMIT_FSIZE"] == [1024 * 1024, 1024 * 1024]
    assert limits["RLIMIT_NOFILE"] == [48, 48]
    assert limits["RLIMIT_CORE"] == [0, 0]


@pytest.mark.parametrize("signum", ["INT", "TERM", "HUP", "PIPE", "XFSZ"])
def test_signals_are_default(launched: Launched, tmp_path: Path, signum: str) -> None:
    # The launcher inherits these as ignored (see the fixture) or ignores them as Python
    # does. A shell, which leaves signals as it finds them, must die from each one.
    script = f'kill -{signum} $$; echo "survived"'
    launched.release(start(tmp_path, executable="/bin/sh", arguments=("-c", script)))
    code, out, _, status = launched.finish()
    assert code == -getattr(signal, f"SIG{signum}")
    assert (out, status) == (b"", b"")


@pytest.mark.parametrize("kind", ["missing", "not executable", "bad directory"])
def test_start_failure_is_reported(launched: Launched, tmp_path: Path, kind: str) -> None:
    target = tmp_path / "program"
    changes: dict[str, Any] = {"executable": str(target)}
    if kind == "not executable":
        target.write_text("synthetic")
        target.chmod(stat.S_IRUSR)
    if kind == "bad directory":
        changes = {"cwd": str(tmp_path / "absent")}
    launched.release(start(tmp_path, **changes))
    code, out, err, status = launched.finish()
    assert (code, out, err, status) == (127, b"", b"", b"F")
