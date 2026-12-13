"""Maintenance races use the real existing locks, not a parallel lock namespace."""

import asyncio
import fcntl
from pathlib import Path

import pytest

from talos.errors import StateError
from talos.forge.ledger import RunLedger
from talos.memory.database import Database
from talos.memory.recovery import open_memory
from talos.operations.maintenance import stopped_state
from talos.operations.rehearsal import rehearse
from talos.state_guard import MAINTENANCE, QUARANTINE


@pytest.fixture
def state(tmp_path: Path) -> Path:
    root = tmp_path.resolve() / "state"
    root.mkdir(mode=0o700)
    database = Database.open(root)
    database.close()
    ledger = RunLedger.open(root)
    ledger.close()
    return root


@pytest.mark.parametrize("owner", ["database", "ledger"])
def test_running_process_prevents_snapshot(state: Path, owner: str) -> None:
    opened = Database.open(state) if owner == "database" else RunLedger.open(state)
    try:
        with pytest.raises(StateError), stopped_state(state):
            pytest.fail("maintenance entered while state was in use")
    finally:
        opened.close()
    assert not (state / MAINTENANCE).exists()
    with stopped_state(state):
        assert (state / MAINTENANCE).exists()


def test_normal_start_cannot_enter_during_snapshot(state: Path) -> None:
    with stopped_state(state):
        for opener in (Database.open, open_memory, RunLedger.open):
            with pytest.raises(StateError, match="inhibited"):
                opener(state)
        with pytest.raises(StateError), stopped_state(state):
            pytest.fail("second maintenance operation entered")
    database = Database.open(state)
    database.close()


def test_interrupted_maintenance_is_persistent(state: Path) -> None:
    with pytest.raises(KeyboardInterrupt), stopped_state(state):
        raise KeyboardInterrupt
    for opener in (Database.open, open_memory, RunLedger.open):
        with pytest.raises(StateError):
            opener(state)
    assert (state / MAINTENANCE).is_file()


def test_failed_completion_sync_restores_inhibition(
    state: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from talos.operations import maintenance

    def failed_sync(path: Path) -> None:
        raise OSError("synthetic completion sync failure")

    monkeypatch.setattr(maintenance, "sync_directory", failed_sync)
    with pytest.raises(OSError), stopped_state(state):
        pass
    assert (state / MAINTENANCE).exists()
    with pytest.raises(StateError):
        Database.open(state)


def test_redirected_database_is_refused_before_open(state: Path, tmp_path: Path) -> None:
    original = state / "memory" / "talos.db"
    other = tmp_path / "synthetic-outside-database"
    original.rename(other)
    original.symlink_to(other)
    before = other.read_bytes()
    with pytest.raises(StateError), stopped_state(state):
        pytest.fail("maintenance followed redirected database")
    assert other.read_bytes() == before


@pytest.mark.parametrize("opener", [Database.open, RunLedger.open])
def test_gate_rechecked_after_lock_acquisition(
    state: Path,
    opener: object,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original = fcntl.flock

    def race(fd: int, operation: int) -> None:
        original(fd, operation)
        (state / MAINTENANCE).touch(mode=0o600)

    monkeypatch.setattr(fcntl, "flock", race)
    with pytest.raises(StateError):
        if opener == Database.open:
            Database.open(state)
        else:
            RunLedger.open(state)
    monkeypatch.setattr(fcntl, "flock", original)
    (state / MAINTENANCE).unlink()
    # The losing opener must also close its just-acquired lock.
    with stopped_state(state):
        pass


@pytest.mark.parametrize("marker", [MAINTENANCE, QUARANTINE])
def test_ancestor_and_malformed_markers_fail_closed(state: Path, marker: str) -> None:
    (state.parent / marker).symlink_to(state.parent / "missing")
    with pytest.raises(StateError):
        Database.open(state)
    with pytest.raises(StateError):
        RunLedger.open(state)


def test_rehearsal_holds_locks_and_stops_cleanly(
    state: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    async def exercise() -> None:
        stop = asyncio.Event()
        task = asyncio.create_task(rehearse(state, stop))
        await asyncio.sleep(0)
        with pytest.raises(StateError), stopped_state(state):
            pytest.fail("rehearsal did not hold the database lock")
        stop.set()
        await task

    asyncio.run(exercise())
    assert capsys.readouterr().out == "rehearsal_ready\nrehearsal_stopped\n"
    with stopped_state(state):
        pass


def test_cancelled_rehearsal_releases_locks(state: Path) -> None:
    async def exercise() -> None:
        task = asyncio.create_task(rehearse(state, asyncio.Event()))
        await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(exercise())
    with stopped_state(state):
        pass
