"""Synthetic snapshots: authentic bytes, complete state, and no activation route."""

import base64
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from talos.errors import StateError
from talos.forge.ledger import RunLedger
from talos.memory.database import Database
from talos.memory.recovery import open_memory
from talos.operations import backup as module
from talos.operations.backup import MAX_BACKUP, backup, generate_key, quarantine, seal, unseal
from talos.operations.maintenance import stopped_state
from talos.operations.paths import create_private, read_private
from talos.operations.snapshot import capture, validate
from talos.state_guard import MAINTENANCE, QUARANTINE
from tests.builders import exact, standing
from tests.memory_world import make_goal, make_task

RELEASE = "a" * 40
MARKER = b"synthetic-private-snapshot-marker"


@pytest.fixture
def offline(tmp_path: Path) -> tuple[Path, Path, Path]:
    base = tmp_path.resolve()
    for name in ("state", "keys", "backups", "restore"):
        (base / name).mkdir(mode=0o700)
    root = base / "state"
    memory = open_memory(root)
    goal = make_goal()
    memory.records.create_goal(goal, MARKER)
    task = make_task(goal.goal_id)
    memory.records.create_task(task, b"synthetic instruction", b"synthetic criterion")
    memory.grants.add(standing())
    memory.grants.add(exact(hashlib.sha256(MARKER).hexdigest()))
    memory.close()
    ledger = RunLedger.open(root)
    ledger.create("fake-local")
    ledger.close()
    create_private(root / "work" / "owner-edit", MARKER)
    key = base / "keys" / "recovery"
    generate_key(key)
    return root, base / "backups" / "snapshot", key


def test_round_trip_is_complete_but_sealed(offline: tuple[Path, Path, Path]) -> None:
    root, output, key = offline
    before = (root / "memory" / "talos.db").read_bytes()
    backup(root, output, key, RELEASE)
    encrypted = output.read_bytes()
    assert MARKER not in encrypted
    snapshot = validate(unseal(encrypted, key.read_bytes()), RELEASE)
    entries = {e.name: e for e in snapshot.entries}
    assert base64.b64decode(entries["work/owner-edit"].payload) == MARKER
    assert base64.b64decode(entries["memory/talos.db"].payload) == before
    assert "memory/lock" not in entries and "runs/lock" not in entries
    assert any(name.startswith("runs/") and name.endswith(".json") for name in entries)
    assert not (root / MAINTENANCE).exists()
    target = root.parent / "restore" / "quarantine"
    quarantine(output, target, key, RELEASE)
    assert {p.name for p in target.iterdir()} == {
        QUARANTINE,
        "snapshot.talos-backup",
        "verified",
    }
    assert not (target / "memory").exists()
    for opener in (Database.open, open_memory, RunLedger.open):
        with pytest.raises(StateError, match="quarantined"):
            opener(target)
    # Even deleting the advisory marker cannot expose old state: only ciphertext exists.
    (target / QUARANTINE).unlink()
    fresh = open_memory(target)
    try:
        assert fresh.database.query("SELECT task_id FROM tasks") == []
        assert fresh.database.query("SELECT grant_id FROM grants") == []
    finally:
        fresh.close()


@pytest.mark.parametrize("change", ["wrong_key", "flip", "truncate", "header", "append"])
def test_authentication_fails_before_publication(
    offline: tuple[Path, Path, Path],
    change: str,
) -> None:
    root, output, key = offline
    backup(root, output, key, RELEASE)
    original = output.read_bytes()
    if change == "wrong_key":
        key.write_bytes(os.urandom(32))
    else:
        altered = {
            "flip": original[:-1] + bytes([original[-1] ^ 1]),
            "truncate": original[:-1],
            "header": b"X" + original[1:],
            "append": original + b"x",
        }[change]
        output.write_bytes(altered)
    target = root.parent / "restore" / "quarantine"
    with pytest.raises(StateError, match="authentication"):
        quarantine(output, target, key, RELEASE)
    assert not target.exists()


@pytest.mark.parametrize(
    "change", ["traversal", "duplicate", "digest", "parent", "schema", "release"]
)
def test_authenticated_malformed_snapshot_is_refused(
    offline: tuple[Path, Path, Path],
    change: str,
) -> None:
    root, output, key = offline
    backup(root, output, key, RELEASE)
    document = json.loads(unseal(output.read_bytes(), key.read_bytes()))
    if change == "traversal":
        document["entries"][0]["name"] = "../escape"
    elif change == "duplicate":
        document["entries"].append(document["entries"][0])
    elif change == "digest":
        document["entries"][-1]["digest"] = "0" * 64
    elif change == "parent":
        document["entries"] = [e for e in document["entries"] if e["name"] != "memory"]
    elif change == "schema":
        document["schema_version"] += 1
    else:
        document["release"] = "b" * 40
    output.write_bytes(seal(json.dumps(document).encode(), key.read_bytes()))
    target = root.parent / "restore" / "quarantine"
    with pytest.raises(StateError):
        quarantine(output, target, key, RELEASE)
    assert not target.exists()


@pytest.mark.parametrize("kind", ["symlink", "hardlink", "fifo", "public", "unknown"])
def test_unsafe_tree_stays_inhibited(offline: tuple[Path, Path, Path], kind: str) -> None:
    root, output, key = offline
    path = root / "work" / "unsafe"
    if kind == "symlink":
        path.symlink_to(key)
    elif kind == "hardlink":
        os.link(root / "work" / "owner-edit", path)
    elif kind == "fifo":
        os.mkfifo(path, mode=0o600)
    elif kind == "public":
        path.write_text("synthetic")
        path.chmod(0o644)
    else:
        (root / "unknown-phase-6-path").mkdir(mode=0o700)
    with pytest.raises(StateError):
        backup(root, output, key, RELEASE)
    assert (root / MAINTENANCE).exists()
    assert not output.exists()


def test_existing_backup_is_never_replaced(offline: tuple[Path, Path, Path]) -> None:
    root, output, key = offline
    backup(root, output, key, RELEASE)
    previous = output.read_bytes()
    with pytest.raises(FileExistsError):
        backup(root, output, key, RELEASE)
    assert output.read_bytes() == previous
    assert (root / MAINTENANCE).exists()


def test_missing_database_is_not_initialized(offline: tuple[Path, Path, Path]) -> None:
    root, output, key = offline
    (root / "memory" / "talos.db").unlink()
    with pytest.raises(StateError):
        backup(root, output, key, RELEASE)
    assert not (root / "memory" / "talos.db").exists()


def test_missing_content_is_refused(offline: tuple[Path, Path, Path]) -> None:
    root, output, key = offline
    (root / "memory" / "content" / hashlib.sha256(MARKER).hexdigest()).unlink()
    with pytest.raises(StateError, match="content"):
        backup(root, output, key, RELEASE)
    assert not output.exists()


def test_publication_failure_preserves_inhibition(
    offline: tuple[Path, Path, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root, output, key = offline

    def full_disk(*args: object) -> None:
        raise OSError("synthetic disk full")

    monkeypatch.setattr(module, "_publish", full_disk)
    with pytest.raises(OSError):
        backup(root, output, key, RELEASE)
    assert (root / MAINTENANCE).exists()
    assert not output.exists()


def test_changing_tree_is_refused(
    offline: tuple[Path, Path, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from talos.operations import snapshot

    root, output, key = offline
    original = read_private

    def changing(path: Path, limit: int) -> bytes:
        data = original(path, limit)
        if path.name == "owner-edit":
            path.write_bytes(b"changed synthetic edit")
        return data

    monkeypatch.setattr(snapshot, "read_private", changing)
    with pytest.raises(StateError, match="changed"):
        backup(root, output, key, RELEASE)
    assert not output.exists()


def test_wrong_release_and_existing_restore_fail(offline: tuple[Path, Path, Path]) -> None:
    root, output, key = offline
    backup(root, output, key, RELEASE)
    target = root.parent / "restore" / "quarantine"
    with pytest.raises(StateError):
        quarantine(output, target, key, "b" * 40)
    target.mkdir(mode=0o700)
    create_private(target / "keep", MARKER)
    with pytest.raises(FileExistsError):
        quarantine(output, target, key, RELEASE)
    assert (target / "keep").read_bytes() == MARKER


def test_key_permissions_size_and_no_overwrite(offline: tuple[Path, Path, Path]) -> None:
    _, _, key = offline
    with pytest.raises(FileExistsError):
        generate_key(key)
    key.chmod(0o644)
    with pytest.raises(StateError):
        read_private(key, 32)
    key.chmod(0o600)
    key.write_bytes(b"x" * 33)
    with pytest.raises(StateError):
        read_private(key, 32)


def test_seal_is_randomized_and_bounded() -> None:
    key = os.urandom(32)
    one = seal(MARKER, key)
    two = seal(MARKER, key)
    assert one != two
    assert unseal(one, key) == unseal(two, key) == MARKER
    with pytest.raises(StateError):
        unseal(b"x" * (MAX_BACKUP + 1), key)


def test_large_state_refused_before_sqlite_copy(
    offline: tuple[Path, Path, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from talos.operations.snapshot import MAX_STATE

    root, output, key = offline
    large = root / "work" / "large"
    with large.open("wb") as stream:
        stream.truncate(MAX_STATE + 1)
    large.chmod(0o600)

    def forbidden_copy(self: Database, max_bytes: int) -> bytes:
        pytest.fail("oversized state reached SQLite copy")

    monkeypatch.setattr(Database, "snapshot_image", forbidden_copy)
    with pytest.raises(StateError, match="size limit"):
        backup(root, output, key, RELEASE)
    assert not output.exists()


def test_database_image_budget_is_checked_before_copy(offline: tuple[Path, Path, Path]) -> None:
    root, _, _ = offline
    database = Database.open(root, migrate=False)
    try:
        with pytest.raises(StateError, match="size limit"):
            database.snapshot_image(1)
    finally:
        database.close()


def test_logical_database_image_checks_references(offline: tuple[Path, Path, Path]) -> None:
    root, _, _ = offline
    with stopped_state(root) as database:
        snapshot = validate(capture(root, database, RELEASE), RELEASE)
        assert snapshot.schema_version == database.version


def test_unclean_sqlite_sidecars_and_latest_commit_are_retained(
    offline: tuple[Path, Path, Path],
) -> None:
    root, output, key = offline
    process = subprocess.Popen([sys.executable, "-m", "tests.fakes.offline_crash", str(root)])
    try:
        assert process.wait(timeout=10) == 0
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=10)
    assert (root / "memory" / "talos.db-wal").stat().st_size > 0
    backup(root, output, key, RELEASE)
    snapshot = validate(unseal(output.read_bytes(), key.read_bytes()), RELEASE)
    entries = {entry.name: entry for entry in snapshot.entries}
    assert "memory/talos.db-wal" in entries
    assert "memory/talos.db-shm" in entries
    from talos.memory.database import inspect_image

    _, digests = inspect_image(base64.b64decode(snapshot.database_image))
    assert hashlib.sha256(b"synthetic goal committed only in WAL").hexdigest() in digests
