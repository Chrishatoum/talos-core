import json
import os
import shutil
import stat
from collections.abc import Iterator
from pathlib import Path

import pytest

from talos import files
from talos.errors import LedgerError
from talos.forge import ledger as ledger_module
from talos.forge.capacity import CapacityLimiter
from talos.forge.ledger import RunLedger, RunPhase, RunRecord
from talos.forge.processes import GroupState

DESTINATION = "synthetic-cloud"


@pytest.fixture
def state(tmp_path: Path) -> Path:
    directory = tmp_path.resolve() / "state"
    directory.mkdir(mode=0o700)
    return directory


@pytest.fixture
def ledger(state: Path) -> Iterator[RunLedger]:
    value = RunLedger.open(state)
    yield value
    value.close()


def mode(path: Path) -> int:
    return stat.S_IMODE(path.lstat().st_mode)


def record_file(state: Path, record: RunRecord) -> Path:
    return state / "runs" / f"{record.run_id}.json"


def entries(log: Path) -> list[dict[str, object]]:
    return [json.loads(line) for line in log.read_text().splitlines()]


def released(ledger: RunLedger, record: RunRecord) -> RunRecord:
    updated = record.model_copy(
        update={"phase": RunPhase.RELEASED, "supervisor_pid": 4001, "worker_pgid": 4002}
    )
    ledger.update(updated)
    return updated


def test_create_persists_before_returning(ledger: RunLedger, state: Path) -> None:
    record = ledger.create(DESTINATION)
    assert record.phase is RunPhase.PREPARING
    assert (record.supervisor_pid, record.worker_pgid) == (None, None)
    path = record_file(state, record)
    assert RunRecord.model_validate_json(path.read_bytes()) == record
    assert mode(path) == 0o600
    assert mode(state / "runs") == 0o700
    assert mode(ledger.workdir(record.run_id)) == 0o700
    assert ledger.workdir(record.run_id).is_dir()
    assert ledger.records() == (record,)


def test_update_replaces_the_record(ledger: RunLedger, state: Path) -> None:
    updated = released(ledger, ledger.create(DESTINATION))
    assert ledger.records() == (updated,)
    assert not list((state / "runs").glob("*.tmp"))


def test_update_of_an_unknown_run_is_refused(ledger: RunLedger) -> None:
    record = ledger.create(DESTINATION)
    ledger.confirm(record.run_id)
    with pytest.raises(LedgerError):
        ledger.update(record)


def test_second_ledger_is_refused(state: Path) -> None:
    first = RunLedger.open(state)
    with pytest.raises(LedgerError):
        RunLedger.open(state)
    first.close()
    RunLedger.open(state).close()


def test_closed_ledger_refuses_writes(state: Path) -> None:
    ledger = RunLedger.open(state)
    ledger.close()
    ledger.close()
    with pytest.raises(LedgerError):
        ledger.create(DESTINATION)


def test_confirm_removes_record_and_workdir(ledger: RunLedger, state: Path) -> None:
    record = ledger.create(DESTINATION)
    (ledger.workdir(record.run_id) / "file").write_text("synthetic")
    ledger.confirm(record.run_id)
    assert ledger.records() == ()
    assert not record_file(state, record).exists()
    assert not ledger.workdir(record.run_id).exists()


def test_confirm_does_not_follow_links(ledger: RunLedger, tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "kept").write_text("synthetic")
    record = ledger.create(DESTINATION)
    (ledger.workdir(record.run_id) / "link").symlink_to(outside)
    ledger.confirm(record.run_id)
    assert (outside / "kept").read_text() == "synthetic"


def test_confirm_keeps_the_record_if_the_workdir_cannot_be_removed(
    ledger: RunLedger, state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    record = ledger.create(DESTINATION)

    def refuse(*args: object, **kwargs: object) -> None:
        raise PermissionError

    monkeypatch.setattr(shutil, "rmtree", refuse)
    with pytest.raises(LedgerError):
        ledger.confirm(record.run_id)
    assert record_file(state, record).exists()
    assert ledger.records() == (record,)


def test_records_survive_reopening(state: Path) -> None:
    first = RunLedger.open(state)
    record = released(first, first.create(DESTINATION))
    first.close()
    second = RunLedger.open(state)
    assert second.records() == (record,)
    assert not second.unreadable
    second.close()


def corrupt(state: Path, kind: str) -> None:
    runs = state / "runs"
    name = "0" * 32
    body = {
        "version": 1,
        "run_id": name,
        "destination_id": DESTINATION,
        "phase": "preparing",
        "created_at": "2026-01-01T00:00:00Z",
    }
    match kind:
        case "bad json":
            (runs / f"{name}.json").write_text("{")
        case "extra key":
            (runs / f"{name}.json").write_text(json.dumps({**body, "extra": 1}))
        case "wrong name":
            (runs / f"{'1' * 32}.json").write_text(json.dumps(body))
        case "dangerous group":
            (runs / f"{name}.json").write_text(json.dumps({**body, "worker_pgid": 1}))
        case "symlink":
            target = state / "elsewhere.json"
            target.write_text(json.dumps(body))
            (runs / f"{name}.json").symlink_to(target)
        case "directory":
            (runs / f"{name}.json").mkdir()
        case "unknown file":
            (runs / "notes.txt").write_text("synthetic")


@pytest.mark.parametrize(
    "kind",
    [
        "bad json",
        "extra key",
        "wrong name",
        "dangerous group",
        "symlink",
        "directory",
        "unknown file",
    ],
)
def test_bad_entry_marks_unreadable(state: Path, kind: str) -> None:
    RunLedger.open(state).close()
    corrupt(state, kind)
    ledger = RunLedger.open(state)
    assert ledger.unreadable
    ledger.close()


def test_leftover_temporary_file_is_discarded(state: Path) -> None:
    first = RunLedger.open(state)
    record = first.create(DESTINATION)
    first.close()
    runs = state / "runs"
    (runs / f"{'2' * 32}.json.tmp").write_text("{")
    (runs / f"{record.run_id}.json.tmp").write_text("{")
    second = RunLedger.open(state)
    assert not second.unreadable
    assert second.records() == (record,)
    assert not list(runs.glob("*.tmp"))
    second.close()


@pytest.mark.parametrize("directory", ["runs", "work"])
def test_open_refuses_a_linked_or_shared_directory(
    state: Path, tmp_path: Path, directory: str
) -> None:
    (tmp_path / "other").mkdir(mode=0o700)
    (state / directory).symlink_to(tmp_path / "other")
    with pytest.raises(LedgerError):
        RunLedger.open(state)
    (state / directory).unlink()
    (state / directory).mkdir()
    (state / directory).chmod(0o755)
    with pytest.raises(LedgerError):
        RunLedger.open(state)


@pytest.mark.parametrize("held", ["supervisor", "worker"])
@pytest.mark.parametrize("found", [GroupState.PRESENT, GroupState.UNKNOWN])
def test_release_refuses_unless_every_group_is_gone(
    ledger: RunLedger, held: str, found: GroupState
) -> None:
    record = released(ledger, ledger.create(DESTINATION))
    blocking = {"supervisor": 4001, "worker": 4002}[held]

    def probe(pgid: int) -> GroupState:
        return found if pgid == blocking else GroupState.GONE

    with pytest.raises(LedgerError, match="still held"):
        ledger.release(record.run_id, probe=probe)
    assert ledger.records() == (record,)
    assert ledger.workdir(record.run_id).exists()
    assert CapacityLimiter(ledger).try_reserve(DESTINATION) is None


def test_release_logs_then_removes(ledger: RunLedger, state: Path) -> None:
    record = released(ledger, ledger.create(DESTINATION))
    probed = ledger.release(record.run_id, probe=lambda pgid: GroupState.GONE)
    assert probed == ((4001, GroupState.GONE), (4002, GroupState.GONE))
    assert ledger.records() == ()
    assert not ledger.workdir(record.run_id).exists()
    log = state / "runs" / "released.log"
    verified, completed = entries(log)
    assert verified["event"] == "cleanup_verified"
    assert completed["event"] == "released"
    for entry in (verified, completed):
        assert entry["run_id"] == record.run_id
        assert entry["destination_id"] == DESTINATION
        assert entry["at"]
    assert verified["probes"] == [[4001, "gone"], [4002, "gone"]]
    assert mode(log) == 0o600


def test_release_whose_record_cannot_be_removed_is_not_logged_as_released(
    ledger: RunLedger, state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    record = released(ledger, ledger.create(DESTINATION))
    real = Path.unlink

    def refuse(path: Path, missing_ok: bool = False) -> None:
        if path == record_file(state, record):
            raise PermissionError
        real(path, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", refuse)
    with pytest.raises(LedgerError, match="record could not be removed"):
        ledger.release(record.run_id, probe=lambda pgid: GroupState.GONE)
    assert ledger.records() == (record,)
    assert record_file(state, record).exists()
    assert CapacityLimiter(ledger).try_reserve(DESTINATION) is None
    log = state / "runs" / "released.log"
    assert [entry["event"] for entry in entries(log)] == ["cleanup_verified"]

    monkeypatch.setattr(Path, "unlink", real)
    ledger.release(record.run_id, probe=lambda pgid: GroupState.GONE)
    assert [entry["event"] for entry in entries(log)] == [
        "cleanup_verified",
        "cleanup_verified",
        "released",
    ]


def test_release_keeps_the_record_if_the_evidence_cannot_be_logged(
    ledger: RunLedger, state: Path
) -> None:
    record = released(ledger, ledger.create(DESTINATION))
    (state / "runs" / "released.log").mkdir()
    with pytest.raises(LedgerError, match="still held"):
        ledger.release(record.run_id, probe=lambda pgid: GroupState.GONE)
    assert ledger.records() == (record,)
    assert record_file(state, record).exists()


def test_release_reports_a_completion_that_could_not_be_logged(
    ledger: RunLedger, state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    record = released(ledger, ledger.create(DESTINATION))
    real = files.write_all
    writes: list[bytes] = []

    def second_fails(descriptor: int, data: bytes) -> None:
        writes.append(data)
        if len(writes) == 2:
            raise OSError
        real(descriptor, data)

    monkeypatch.setattr(ledger_module, "write_all", second_fails)
    with pytest.raises(LedgerError, match="was released, but"):
        ledger.release(record.run_id, probe=lambda pgid: GroupState.GONE)
    assert ledger.records() == ()
    assert not record_file(state, record).exists()


def test_release_of_a_preparing_record_without_ids(ledger: RunLedger) -> None:
    record = ledger.create(DESTINATION)

    def never(pgid: int) -> GroupState:
        raise AssertionError("nothing to probe")

    assert ledger.release(record.run_id, probe=never) == ()
    assert ledger.records() == ()


def test_release_refuses_a_released_record_without_group_id(ledger: RunLedger) -> None:
    record = ledger.create(DESTINATION)
    ledger.update(record.model_copy(update={"phase": RunPhase.RELEASED}))
    with pytest.raises(LedgerError, match="still held"):
        ledger.release(record.run_id, probe=lambda pgid: GroupState.GONE)
    assert ledger.records()


def test_release_refuses_a_group_that_cannot_be_probed(ledger: RunLedger) -> None:
    """The default probe refuses TALOS's own group rather than reporting it gone."""
    record = ledger.create(DESTINATION)
    ledger.update(record.model_copy(update={"supervisor_pid": os.getpgrp()}))
    with pytest.raises(LedgerError, match="still held"):
        ledger.release(record.run_id)


@pytest.mark.parametrize("run_id", ["../x", "", "A" * 32, "0" * 31, "0" * 32])
def test_release_refuses_a_malformed_or_unknown_run_id(ledger: RunLedger, run_id: str) -> None:
    with pytest.raises(LedgerError):
        ledger.release(run_id)


@pytest.mark.parametrize("mode_bits", [0o500, 0o000])
def test_confirm_removes_directories_the_program_made_unwritable(
    ledger: RunLedger, mode_bits: int
) -> None:
    record = ledger.create(DESTINATION)
    outer = ledger.workdir(record.run_id) / "cache"
    inner = outer / "module"
    inner.mkdir(parents=True)
    (inner / "file").write_text("synthetic")
    inner.chmod(mode_bits)
    outer.chmod(mode_bits)
    ledger.workdir(record.run_id).chmod(0o500)
    ledger.confirm(record.run_id)
    assert ledger.records() == ()
    assert not ledger.workdir(record.run_id).exists()


def test_restoring_access_does_not_follow_links(ledger: RunLedger, tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    outside.chmod(0o500)
    record = ledger.create(DESTINATION)
    locked = ledger.workdir(record.run_id) / "locked"
    locked.mkdir()
    (locked / "link").symlink_to(outside)
    locked.chmod(0o500)
    try:
        ledger.confirm(record.run_id)
        assert mode(outside) == 0o500
    finally:
        outside.chmod(0o700)


@pytest.mark.parametrize("kind", ["link", "file"])
def test_confirm_removes_a_replaced_workdir(ledger: RunLedger, tmp_path: Path, kind: str) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "kept").write_text("synthetic")
    record = ledger.create(DESTINATION)
    workdir = ledger.workdir(record.run_id)
    workdir.rmdir()
    if kind == "link":
        workdir.symlink_to(outside)
    else:
        workdir.write_text("synthetic")
    ledger.confirm(record.run_id)
    assert ledger.records() == ()
    assert not workdir.is_symlink() and not workdir.exists()
    assert (outside / "kept").read_text() == "synthetic"


def test_a_release_that_cannot_remove_the_run_is_not_logged(
    ledger: RunLedger, state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    record = released(ledger, ledger.create(DESTINATION))

    def refuse(*args: object, **kwargs: object) -> None:
        raise PermissionError

    monkeypatch.setattr(shutil, "rmtree", refuse)
    with pytest.raises(LedgerError, match="still held"):
        ledger.release(record.run_id, probe=lambda pgid: GroupState.GONE)
    assert ledger.records() == (record,)
    assert not (state / "runs" / "released.log").exists()
