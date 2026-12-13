"""Real local processes, synthetic state only; no systemd or network needed."""

import os
import selectors
import signal
import subprocess
import sys
from pathlib import Path

import pytest

from talos.errors import StateError
from talos.memory.database import Database
from talos.operations.maintenance import stopped_state
from talos.state_guard import MAINTENANCE


@pytest.mark.parametrize("termination", [signal.SIGTERM, signal.SIGKILL])
def test_foreground_rehearsal_releases_process_locks(tmp_path: Path, termination: int) -> None:
    root = tmp_path.resolve() / "state"
    root.mkdir(mode=0o700)
    database = Database.open(root)
    database.close()
    process = subprocess.Popen(
        [sys.executable, "-m", "talos.operations.rehearsal", str(root)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        assert process.stdout is not None
        with selectors.DefaultSelector() as selector:
            selector.register(process.stdout, selectors.EVENT_READ)
            assert selector.select(timeout=10), "rehearsal did not become ready"
        assert process.stdout.readline() == b"rehearsal_ready\n"
        with pytest.raises(StateError), stopped_state(root):
            pytest.fail("maintenance entered while rehearsal was running")
        process.send_signal(termination)
        stdout, stderr = process.communicate(timeout=10)
        assert stderr == b""
        if termination == signal.SIGTERM:
            assert process.returncode == 0
            assert stdout == b"rehearsal_stopped\n"
        else:
            assert process.returncode == -signal.SIGKILL
        with stopped_state(root):
            pass
    finally:
        if process.poll() is None:
            process.kill()
        process.communicate(timeout=10)


def test_abrupt_maintenance_process_death_leaves_gate(tmp_path: Path) -> None:
    root = tmp_path.resolve() / "state"
    root.mkdir(mode=0o700)
    database = Database.open(root)
    database.close()
    source = (
        "import os, sys\n"
        "from pathlib import Path\n"
        "from talos.operations.maintenance import stopped_state\n"
        "with stopped_state(Path(sys.argv[1])):\n"
        "    os._exit(23)\n"
    )
    process = subprocess.Popen([sys.executable, "-c", source, str(root)])
    try:
        assert process.wait(timeout=10) == 23
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=10)
    assert (root / MAINTENANCE).exists()
    with pytest.raises(StateError):
        Database.open(root)


def test_inhibited_rehearsal_uses_permanent_exit_code(tmp_path: Path) -> None:
    root = tmp_path.resolve() / "state"
    root.mkdir(mode=0o700)
    (root / MAINTENANCE).touch(mode=0o600)
    process = subprocess.Popen(
        [sys.executable, "-m", "talos.operations.rehearsal", str(root)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        stdout, stderr = process.communicate(timeout=10)
        assert process.returncode == 78
        assert stdout == b"rehearsal_blocked\n"
        assert stderr == b""
        assert not (root / "memory").exists()
    finally:
        if process.poll() is None:
            os.kill(process.pid, signal.SIGKILL)
            process.communicate(timeout=10)
