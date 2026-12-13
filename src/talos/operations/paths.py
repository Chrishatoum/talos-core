"""Bounded private I/O for offline maintenance; fixed errors only."""

import os
import stat
from pathlib import Path

from talos.errors import StateError
from talos.files import sync_directory, write_all


def directory(path: Path) -> None:
    if not path.is_absolute() or str(path) != os.path.realpath(path):
        raise StateError("maintenance requires physical absolute paths")
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise StateError("maintenance directory is not private")


def read_private(path: Path, limit: int) -> bytes:
    directory(path.parent)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info = os.fstat(fd)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_mode & 0o077
            or info.st_nlink != 1
            or info.st_size > limit
        ):
            raise StateError("maintenance file is unsafe or too large")
        with os.fdopen(fd, "rb", closefd=False) as stream:
            data = stream.read(limit + 1)
        if len(data) > limit or info != os.fstat(fd):
            # atime may change on read; compare only security/identity and change fields below.
            after = os.fstat(fd)
            if len(data) > limit or fingerprint(info) != fingerprint(after):
                raise StateError("maintenance file changed while reading")
        return data
    finally:
        os.close(fd)


def fingerprint(info: os.stat_result) -> tuple[int, ...]:
    return (
        info.st_dev,
        info.st_ino,
        info.st_mode,
        info.st_uid,
        info.st_nlink,
        info.st_size,
        info.st_mtime_ns,
        info.st_ctime_ns,
    )


def create_private(path: Path, data: bytes) -> None:
    directory(path.parent)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        write_all(fd, data)
    finally:
        os.close(fd)
    sync_directory(path.parent)
