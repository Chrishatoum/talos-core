"""One small record per run, kept until there is evidence that its processes are gone.

A record is written before anything starts and removed only on confirmed cleanup or an
owner's release. Any record found at startup holds its destination. Records contain ids and
times, never content. Anything running as the same user can edit them.
"""

import contextlib
import fcntl
import json
import os
import re
import secrets
import shutil
import stat
from collections.abc import Callable
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Literal

from pydantic import AwareDatetime, Field, StringConstraints, ValidationError

from talos.errors import LedgerError
from talos.forge.processes import GroupState, probe_group
from talos.models import Name, StrictModel

_RUN_ID = re.compile(r"[0-9a-f]{32}")
_MAX_RECORD_BYTES = 4096
_LOCK = "lock"
_LOG = "released.log"

ProcessId = Annotated[int, Field(gt=1)]


class RunPhase(StrEnum):
    PREPARING = "preparing"  # go has not been sent
    RELEASED = "released"  # go may have been sent


class RunRecord(StrictModel):
    version: Literal[1] = 1
    run_id: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{32}$")]
    destination_id: Name
    phase: RunPhase
    created_at: AwareDatetime
    supervisor_pid: ProcessId | None = None
    worker_pgid: ProcessId | None = None


def _private_directory(path: Path) -> None:
    with contextlib.suppress(FileExistsError):
        path.mkdir(mode=0o700)
        path.chmod(0o700)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise LedgerError("a run directory must be a private directory owned by this user")


def _sync_directory(path: Path) -> None:
    descriptor = os.open(path, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _restore_owner_access(directory: Path) -> None:
    """Give the owner access to every real directory below, without following links."""
    pending = [directory]
    while pending:
        current = pending.pop()
        info = current.lstat()
        if not stat.S_ISDIR(info.st_mode):
            continue
        mode = stat.S_IMODE(info.st_mode) | stat.S_IRWXU
        current.chmod(mode, follow_symlinks=os.chmod not in os.supports_follow_symlinks)
        pending.extend(current.iterdir())


def _remove_tree(path: Path) -> None:
    """Remove whatever a program left at ``path``. Links are removed, never followed."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return
    if not stat.S_ISDIR(info.st_mode):
        path.unlink()
        return
    try:
        shutil.rmtree(path)
    except PermissionError:
        # A program may leave directories it made unwritable, as some build caches do.
        _restore_owner_access(path)
        shutil.rmtree(path)


def _write_all(descriptor: int, data: bytes) -> None:
    while data:
        data = data[os.write(descriptor, data) :]
    os.fsync(descriptor)


def _read_record(path: Path) -> RunRecord:
    """Raise ``OSError`` or ``ValueError`` for anything but a well-formed record file."""
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            raise ValueError("not a regular file")
        data = os.read(descriptor, _MAX_RECORD_BYTES + 1)
    finally:
        os.close(descriptor)
    if len(data) > _MAX_RECORD_BYTES:
        raise ValueError("record is too large")
    record = RunRecord.model_validate_json(data)
    if path.name != f"{record.run_id}.json":
        raise ValueError("record name does not match")
    return record


class RunLedger:
    """Exclusive owner of the run records under one state root. Use ``open``."""

    def __init__(self, state_root: Path, lock: int) -> None:
        self._runs = state_root / "runs"
        self._work = state_root / "work"
        self._lock: int | None = lock
        self._records: dict[str, RunRecord] = {}
        self._unreadable = False

    @classmethod
    def open(cls, state_root: Path) -> "RunLedger":
        runs = state_root / "runs"
        try:
            _private_directory(runs)
            _private_directory(state_root / "work")
            lock = os.open(runs / _LOCK, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        except OSError:
            raise LedgerError("the run records could not be opened") from None
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(lock)
            raise LedgerError("another TALOS process holds the run records") from None
        ledger = cls(state_root, lock)
        try:
            ledger._load()
        except OSError:
            ledger.close()
            raise LedgerError("the run records could not be read") from None
        return ledger

    def _load(self) -> None:
        for path in sorted(self._runs.iterdir()):
            if path.name in (_LOCK, _LOG):
                continue
            stem, _, suffix = path.name.partition(".")
            if _RUN_ID.fullmatch(stem) and suffix == "json.tmp":
                # An unfinished write: the earlier record, if any, still stands. Without
                # one, creation never completed, so nothing was started.
                path.unlink()
                continue
            try:
                if not (_RUN_ID.fullmatch(stem) and suffix == "json"):
                    raise ValueError("unexpected entry")
                record = _read_record(path)
            except (OSError, ValueError, ValidationError):
                self._unreadable = True
                continue
            self._records[record.run_id] = record

    def close(self) -> None:
        if self._lock is not None:
            os.close(self._lock)
            self._lock = None

    @property
    def unreadable(self) -> bool:
        """Something in the records could not be understood. Everything must be held."""
        return self._unreadable

    def records(self) -> tuple[RunRecord, ...]:
        return tuple(self._records.values())

    def create(self, destination_id: str) -> RunRecord:
        """Persist a new record, then make its working directory."""
        record = RunRecord(
            run_id=secrets.token_hex(16),
            destination_id=destination_id,
            phase=RunPhase.PREPARING,
            created_at=datetime.now(UTC),
        )
        self._write(record)
        try:
            self.workdir(record.run_id).mkdir(mode=0o700)
            self.workdir(record.run_id).chmod(0o700)
        except OSError:
            self.confirm(record.run_id)  # nothing has been started
            raise LedgerError("the working directory could not be created") from None
        return record

    def update(self, record: RunRecord) -> None:
        if record.run_id not in self._records:
            raise LedgerError("unknown run")
        self._write(record)

    def workdir(self, run_id: str) -> Path:
        if not _RUN_ID.fullmatch(run_id):
            raise LedgerError("invalid run id")
        return self._work / run_id

    def confirm(self, run_id: str) -> None:
        """Remove the working directory and then the record. Call only with evidence."""
        self._remove_workdir(run_id)
        self._remove_record(run_id)

    def _remove_workdir(self, run_id: str) -> None:
        self._require_open()
        try:
            _remove_tree(self.workdir(run_id))
        except OSError:
            raise LedgerError(
                "the working directory could not be removed, so the run is still held"
            ) from None

    def _remove_record(self, run_id: str) -> None:
        try:
            (self._runs / f"{run_id}.json").unlink(missing_ok=True)
            _sync_directory(self._runs)
        except OSError:
            raise LedgerError("a run record could not be removed") from None
        self._records.pop(run_id, None)

    def release(
        self, run_id: str, probe: Callable[[int], GroupState] = probe_group
    ) -> tuple[tuple[int, GroupState], ...]:
        """The owner's release: refused unless every recorded process group is gone.

        The log gets ``cleanup_verified`` while the run is still held, then ``released``
        once its record is gone. Only the second means the release completed.
        """
        self._require_open()
        if not _RUN_ID.fullmatch(run_id) or run_id not in self._records:
            raise LedgerError("unknown run")
        record = self._records[run_id]
        held = "the run is still held and its capacity stays reserved"
        if record.phase is RunPhase.RELEASED and record.worker_pgid is None:
            raise LedgerError(f"{held}: the program may have run and its group is not recorded")
        probed: list[tuple[int, GroupState]] = []
        for pgid in (record.supervisor_pid, record.worker_pgid):
            if pgid is None:
                continue
            try:
                state = probe(pgid)
            except ValueError:
                state = GroupState.UNKNOWN
            if state is not GroupState.GONE:
                raise LedgerError(f"{held}: process group {pgid} is {state.value}")
            probed.append((pgid, state))
        self._remove_workdir(run_id)
        try:
            self._log("cleanup_verified", record, probes=[[p, s.value] for p, s in probed])
        except OSError:
            raise LedgerError("the release could not be logged, so the run is still held") from None
        self._remove_record(run_id)
        try:
            self._log("released", record)
        except OSError:
            raise LedgerError(
                "the run was released, but its completion could not be logged"
            ) from None
        return tuple(probed)

    def _log(self, event: str, record: RunRecord, **details: object) -> None:
        entry = {
            "event": event,
            "run_id": record.run_id,
            "destination_id": record.destination_id,
            "at": datetime.now(UTC).isoformat(),
            **details,
        }
        flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW
        descriptor = os.open(self._runs / _LOG, flags, 0o600)
        try:
            _write_all(descriptor, json.dumps(entry).encode("ascii") + b"\n")
        finally:
            os.close(descriptor)

    def _write(self, record: RunRecord) -> None:
        self._require_open()
        target = self._runs / f"{record.run_id}.json"
        temporary = self._runs / f"{record.run_id}.json.tmp"
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
        try:
            descriptor = os.open(temporary, flags, 0o600)
            try:
                _write_all(descriptor, record.model_dump_json().encode("utf-8"))
            finally:
                os.close(descriptor)
            temporary.replace(target)
            # The record exists from here, even if the next step fails.
            self._records[record.run_id] = record
            _sync_directory(self._runs)
        except OSError:
            with contextlib.suppress(OSError):
                temporary.unlink(missing_ok=True)
            raise LedgerError("a run record could not be saved") from None

    def _require_open(self) -> None:
        if self._lock is None:
            raise LedgerError("the run records are closed")
