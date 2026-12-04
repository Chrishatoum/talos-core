"""Private directories and durable writes shared by the run ledger and the state database."""

import fcntl
import os
from pathlib import Path

import pytest

from talos import files


def test_creates_a_private_directory(tmp_path: Path) -> None:
    target = tmp_path / "private"
    assert files.ensure_private_directory(target) is True
    assert target.stat().st_mode & 0o777 == 0o700
    assert files.ensure_private_directory(target) is True


def test_refuses_link_file_and_shared_directory(tmp_path: Path) -> None:
    real = tmp_path / "real"
    real.mkdir(mode=0o700)
    link = tmp_path / "link"
    link.symlink_to(real)
    plain = tmp_path / "plain"
    plain.write_bytes(b"x")
    shared = tmp_path / "shared"
    shared.mkdir()
    shared.chmod(0o755)
    assert files.ensure_private_directory(link) is False
    assert files.ensure_private_directory(plain) is False
    assert files.ensure_private_directory(shared) is False


def test_write_all_survives_short_writes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    real = os.write
    monkeypatch.setattr(os, "write", lambda fd, data: real(fd, bytes(data[:1])))
    path = tmp_path / "out"
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT, 0o600)
    try:
        files.write_all(descriptor, b"abcdef")
    finally:
        os.close(descriptor)
    assert path.read_bytes() == b"abcdef"


def test_sync_uses_full_sync_when_available(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[tuple[int, int]] = []
    monkeypatch.setattr(fcntl, "F_FULLFSYNC", 51, raising=False)
    monkeypatch.setattr(fcntl, "fcntl", lambda fd, cmd: calls.append((fd, cmd)))
    descriptor = os.open(tmp_path / "f", os.O_WRONLY | os.O_CREAT, 0o600)
    try:
        files.sync(descriptor)
    finally:
        os.close(descriptor)
    assert calls == [(descriptor, 51)]


def test_sync_falls_back_to_fsync(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delattr(fcntl, "F_FULLFSYNC", raising=False)
    synced: list[int] = []
    monkeypatch.setattr(os, "fsync", synced.append)
    descriptor = os.open(tmp_path / "f", os.O_WRONLY | os.O_CREAT, 0o600)
    try:
        files.sync(descriptor)
    finally:
        os.close(descriptor)
    assert synced == [descriptor]


def test_sync_directory_opens_and_closes(tmp_path: Path) -> None:
    files.sync_directory(tmp_path)
