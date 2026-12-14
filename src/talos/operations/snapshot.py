"""Bounded, lossless stopped-state format. No archive extraction API exists."""

import base64
import binascii
import hashlib
import os
import stat
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Literal

from pydantic import Field, ValidationError

from talos.errors import StateError
from talos.memory.database import Database, inspect_image
from talos.models import StrictModel
from talos.operations.paths import directory, fingerprint, read_private
from talos.state_guard import MAINTENANCE, require_no_nested_mounts

MAX_STATE = 32 * 1024 * 1024
MAX_PLAIN = 64 * 1024 * 1024
MAX_ENTRIES = 10000
ROOTS = {"memory", "runs", "work", "workspace"}
# runtime/ holds the live socket and health file: never captured, never restored.
EXCLUDED = {"memory/lock", "runs/lock", "runtime", MAINTENANCE}


class Entry(StrictModel):
    name: str = Field(max_length=1024)
    kind: Literal["file", "directory"]
    mode: int = Field(ge=0, le=0o777)
    size: int = Field(ge=0, le=MAX_STATE)
    digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    payload: str = Field(repr=False)


class Snapshot(StrictModel):
    format: Literal[1]
    release: str = Field(pattern=r"^[0-9a-f]{40}$")
    created_at: str
    schema_version: int = Field(gt=0)
    entries: tuple[Entry, ...] = Field(max_length=MAX_ENTRIES)
    database_image: str = Field(repr=False)


def _encode(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _decode(data: str) -> bytes:
    try:
        return base64.b64decode(data, validate=True)
    except (ValueError, binascii.Error):
        raise StateError("snapshot payload is invalid") from None


_UNREPAIRED = (
    "a goal workspace is readable by other users: run `talos workspace repair <goal>` first"
)
_UNSAFE_WORKSPACE = (
    "a goal workspace holds a link, a hard-linked or special file or another user's entry;"
    " remove it before the backup (an editor's lock file is a common cause)"
)


def _shared(info: os.stat_result) -> bool:
    """Group/other access on a plain file or folder: how Git wrote files before the
    owner-only umask. Links and special files fall through to the general refusal."""
    regular = stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode)
    return regular and bool(info.st_mode & 0o077) and not info.st_mode & 0o7000


def _unsafe(path: Path, info: os.stat_result, device: int) -> bool:
    """Anything a snapshot refuses: another device or a mount, another owner, special
    permission bits, anything but a file or folder, a hard-linked file."""
    return (
        info.st_dev != device
        or path.is_mount()
        or info.st_uid != os.getuid()
        or bool(info.st_mode & 0o7077)
        or not (stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode))
        or (stat.S_ISREG(info.st_mode) and info.st_nlink != 1)
    )


def require_private_workspace(root: Path) -> None:
    """Checked before maintenance takes its hold, with the same rules the snapshot applies
    under the hold, so known workspace conditions refuse without inhibiting startup. Never
    follows links; capture re-checks everything under the lock (P8-09)."""
    require_no_nested_mounts(root)
    top = root / "workspace"
    try:
        info = top.lstat()
    except FileNotFoundError:
        return
    except OSError:
        raise StateError(_UNSAFE_WORKSPACE) from None
    device = root.stat().st_dev

    def unreadable(error: OSError) -> None:
        raise StateError(_UNSAFE_WORKSPACE) from None

    if _unsafe(top, info, device):
        raise StateError(_UNREPAIRED if _shared(info) else _UNSAFE_WORKSPACE)
    for parent, folders, names in os.walk(top, onerror=unreadable, followlinks=False):
        for name in (*folders, *names):
            path = Path(parent) / name
            try:
                info = path.lstat()
            except OSError:
                raise StateError(_UNSAFE_WORKSPACE) from None
            if _shared(info):
                raise StateError(_UNREPAIRED)
            if _unsafe(path, info, device):
                raise StateError(_UNSAFE_WORKSPACE)


def _inventory(root: Path) -> dict[str, tuple[int, ...]]:
    """Reject links, mounted trees and special files before reading any payload."""
    directory(root)
    device = root.stat().st_dev
    found: dict[str, tuple[int, ...]] = {}

    def visit(parent: Path, depth: int) -> None:
        if depth > 32:
            raise StateError("snapshot tree is too deep")
        for path in sorted(parent.iterdir()):
            name = path.relative_to(root).as_posix()
            if name in EXCLUDED:
                continue
            if name.split("/")[0] not in ROOTS:
                raise StateError("snapshot contains an unsupported state directory")
            info = path.lstat()
            if name.startswith("workspace/") and _shared(info):
                raise StateError(_UNREPAIRED)
            if _unsafe(path, info, device):
                raise StateError("snapshot tree contains unsafe entries")
            found[name] = fingerprint(info)
            if len(found) > MAX_ENTRIES:
                raise StateError("snapshot has too many entries")
            if stat.S_ISDIR(info.st_mode):
                visit(path, depth + 1)

    require_no_nested_mounts(root)
    visit(root, 0)
    return found


def capture(root: Path, database: Database, release: str) -> bytes:
    """Caller holds both existing locks and persistent maintenance inhibition."""
    before = _inventory(root)
    source_size = sum(info[5] for info in before.values() if stat.S_ISREG(info[2]))
    if source_size > MAX_STATE:
        raise StateError("snapshot exceeds the offline size limit")
    entries: list[Entry] = []
    image = database.snapshot_image(MAX_STATE - source_size)
    total = len(image)
    for name in before:
        info = (root / name).lstat()
        is_file = stat.S_ISREG(info.st_mode)
        data = read_private(root / name, MAX_STATE - total) if is_file else b""
        total += len(data)
        if total > MAX_STATE:
            raise StateError("snapshot exceeds the offline size limit")
        entries.append(
            Entry(
                name=name,
                kind="file" if is_file else "directory",
                mode=stat.S_IMODE(info.st_mode),
                size=len(data),
                digest=hashlib.sha256(data).hexdigest(),
                payload=_encode(data),
            )
        )
    if before != _inventory(root):
        raise StateError("snapshot tree changed during capture")
    try:
        snapshot = Snapshot(
            format=1,
            release=release,
            created_at=datetime.now(UTC).isoformat(),
            schema_version=database.version,
            entries=tuple(entries),
            database_image=_encode(image),
        )
        result = snapshot.model_dump_json().encode()
    except ValidationError:
        raise StateError("snapshot metadata is invalid") from None
    validate(result, release)
    return result


def validate(data: bytes, release: str) -> Snapshot:
    """Validate all bytes without extracting names or returning an active database."""
    if len(data) > MAX_PLAIN:
        raise StateError("snapshot exceeds the offline size limit")
    try:
        snapshot = Snapshot.model_validate_json(data)
        when = datetime.fromisoformat(snapshot.created_at)
        if when.tzinfo is None or snapshot.release != release:
            raise ValueError
    except (ValidationError, ValueError):
        raise StateError("snapshot metadata or release is invalid") from None
    image = _decode(snapshot.database_image)
    total = len(image)
    payloads: dict[str, bytes] = {}
    kinds: dict[str, str] = {}
    for entry in snapshot.entries:
        path = PurePosixPath(entry.name)
        if (
            not entry.name
            or path.is_absolute()
            or ".." in path.parts
            or str(path) != entry.name
            or "\\" in entry.name
            or any(ord(c) < 32 for c in entry.name)
            or len(path.parts) > 33
            or path.parts[0] not in ROOTS
            or entry.name in EXCLUDED
            or entry.name in kinds
            or entry.mode & 0o077
        ):
            raise StateError("snapshot entry is invalid")
        payload = _decode(entry.payload)
        total += len(payload)
        if total > MAX_STATE:
            raise StateError("snapshot exceeds the offline size limit")
        if len(payload) != entry.size or hashlib.sha256(payload).hexdigest() != entry.digest:
            raise StateError("snapshot entry digest is invalid")
        if entry.kind == "directory" and payload:
            raise StateError("snapshot directory has content")
        kinds[entry.name] = entry.kind
        payloads[entry.name] = payload
    for name in kinds:
        parent = PurePosixPath(name).parent
        if str(parent) != "." and kinds.get(str(parent)) != "directory":
            raise StateError("snapshot parent is missing")
    if kinds.get("memory/talos.db") != "file" or kinds.get("memory/initialized") != "file":
        raise StateError("snapshot database is missing")
    version, digests = inspect_image(image)
    if version != snapshot.schema_version:
        raise StateError("snapshot schema is invalid")
    for digest in digests:
        content = payloads.get(f"memory/content/{digest}")
        if content is None or hashlib.sha256(content).hexdigest() != digest:
            raise StateError("snapshot referenced content is damaged")
    return snapshot
