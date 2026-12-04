"""Private directories and durable writes. Shared by the run ledger and the state database."""

import contextlib
import fcntl
import os
import stat
from pathlib import Path


def ensure_private_directory(path: Path) -> bool:
    """Create ``path`` with mode 0700 if missing. ``False`` unless it is a real directory
    owned by this user and closed to group and others. Raises ``OSError`` on I/O failure."""
    with contextlib.suppress(FileExistsError):
        path.mkdir(mode=0o700)
        path.chmod(0o700)
    info = path.lstat()
    return stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid() and not info.st_mode & 0o077


def sync(descriptor: int) -> None:
    """Flush to stable storage: ``F_FULLFSYNC`` where the platform has it, else ``fsync``."""
    full = getattr(fcntl, "F_FULLFSYNC", None)
    if full is not None:
        fcntl.fcntl(descriptor, full)
    else:
        os.fsync(descriptor)


def write_all(descriptor: int, data: bytes) -> None:
    """Write every byte, then sync."""
    while data:
        data = data[os.write(descriptor, data) :]
    sync(descriptor)


def sync_directory(path: Path) -> None:
    descriptor = os.open(path, os.O_RDONLY)
    try:
        sync(descriptor)
    finally:
        os.close(descriptor)
