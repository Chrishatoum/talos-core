"""Offline lock protocol. Host service inhibition remains an administrator operation."""

import contextlib
import fcntl
import os
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from talos.errors import StateError
from talos.files import sync_directory
from talos.memory.database import Database
from talos.operations.paths import create_private, directory
from talos.state_guard import MAINTENANCE, require_active_state


@contextmanager
def stopped_state(root: Path) -> Iterator[Database]:
    """DB lock -> run lock -> durable inhibit -> work -> clear inhibit -> unlock.

    A contender starting before either lock makes maintenance fail without a snapshot.
    Openers check inhibition again after locking, closing the check/acquire race.
    Any failed/interrupted operation after inhibition leaves a persistent stop.
    Caller must mask/stop the host service and quiesce editors before entering.
    This protocol itself never calls systemd or restarts a service.
    """
    directory(root)
    require_active_state(root)
    directory(root / "memory")
    # Refuse redirected/unsafe SQLite files before SQLite can follow them.
    for name in ("talos.db", "lock", "talos.db-wal", "talos.db-shm", "talos.db-journal"):
        try:
            info = (root / "memory" / name).lstat()
        except FileNotFoundError:
            if name in ("talos.db", "lock"):
                raise StateError("maintenance requires existing state") from None
            continue
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1
            or info.st_uid != os.getuid()
            or info.st_mode & 0o077
        ):
            raise StateError("maintenance database files are unsafe")
    database = Database.open(root, migrate=False)
    ledger_lock: int | None = None
    try:
        if database.pending:
            raise StateError("maintenance requires the exact current schema")
        # Even a previously unused run ledger needs its normal lock inode. Never unlink it.
        runs = root / "runs"
        if not runs.exists():
            runs.mkdir(mode=0o700)
        directory(runs)
        ledger_lock = os.open(runs / "lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        info = os.fstat(ledger_lock)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.getuid():
            raise StateError("maintenance lock is unsafe")
        try:
            fcntl.flock(ledger_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise StateError("another TALOS process holds run records") from None
        require_active_state(root)
        create_private(
            root / MAINTENANCE, b"offline maintenance; interruption requires inspection\n"
        )
        yield database
        # Success only. On failure the marker deliberately survives reboot.
        try:
            (root / MAINTENANCE).unlink()
            sync_directory(root)
        except BaseException:
            # The independent host mask remains essential when storage itself fails.
            with contextlib.suppress(OSError):
                create_private(root / MAINTENANCE, b"maintenance completion failed\n")
            raise
    finally:
        if ledger_lock is not None:
            os.close(ledger_lock)
        database.close()
