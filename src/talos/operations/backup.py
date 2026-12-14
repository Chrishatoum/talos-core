"""Authenticated offline snapshots and sealed quarantine publication.

AES-256-GCM-SIV authenticates the complete envelope under an owner-held symmetric
key. Hashes inside the encrypted manifest are consistency checks, not signatures.
"""

import os
import secrets
import tempfile
from pathlib import Path

from cryptography.exceptions import InvalidTag, UnsupportedAlgorithm
from cryptography.hazmat.primitives.ciphers.aead import AESGCMSIV

from talos.errors import StateError
from talos.files import sync_directory
from talos.operations.maintenance import stopped_state
from talos.operations.paths import create_private, directory, read_private
from talos.operations.snapshot import MAX_PLAIN, capture, require_private_workspace, validate
from talos.state_guard import QUARANTINE

MAGIC = b"TALOS-BACKUP-1\x00"
MAX_BACKUP = MAX_PLAIN + len(MAGIC) + 12 + 16


def generate_key(path: Path) -> None:
    """Private file only; never print a recovery key. Caller chooses an external root."""
    create_private(path, secrets.token_bytes(32))


def _key(path: Path) -> bytes:
    data = read_private(path, 32)
    if len(data) != 32:
        raise StateError("backup key must contain 32 random bytes")
    return data


def seal(plaintext: bytes, key: bytes) -> bytes:
    if len(key) != 32 or len(plaintext) > MAX_PLAIN:
        raise StateError("backup key or size is invalid")
    nonce = secrets.token_bytes(12)
    try:
        return MAGIC + nonce + AESGCMSIV(key).encrypt(nonce, plaintext, MAGIC)
    except UnsupportedAlgorithm:
        raise StateError("authenticated backup encryption is unavailable") from None


def unseal(envelope: bytes, key: bytes) -> bytes:
    if len(key) != 32 or len(envelope) > MAX_BACKUP or not envelope.startswith(MAGIC):
        raise StateError("backup authentication failed")
    offset = len(MAGIC)
    try:
        return AESGCMSIV(key).decrypt(
            envelope[offset : offset + 12], envelope[offset + 12 :], MAGIC
        )
    except (InvalidTag, ValueError):
        raise StateError("backup authentication failed") from None
    except UnsupportedAlgorithm:
        raise StateError("authenticated backup encryption is unavailable") from None


def _separate(first: Path, second: Path) -> None:
    if first.is_relative_to(second) or second.is_relative_to(first):
        raise StateError("backup, keys and state must be separate")


def _publish(path: Path, data: bytes) -> None:
    """No overwrite: fsync staging, hard-link atomically, sync directory, remove staging."""
    directory(path.parent)
    with tempfile.TemporaryDirectory(prefix=".talos-publish-", dir=path.parent) as temporary:
        staging = Path(temporary) / "sealed"
        create_private(staging, data)
        os.link(staging, path, follow_symlinks=False)
        sync_directory(path.parent)


def backup(root: Path, destination: Path, key_file: Path, release: str) -> None:
    """Offline only. Failure after lock acquisition intentionally inhibits startup."""
    directory(root)
    directory(destination.parent)
    directory(key_file.parent)
    _separate(root, destination.parent)
    _separate(root, key_file.parent)
    _separate(destination.parent, key_file.parent)
    key = _key(key_file)
    require_private_workspace(root)
    with stopped_state(root) as database:
        plaintext = capture(root, database, release)
        initial = validate(plaintext, release)
        envelope = seal(plaintext, key)
        if unseal(envelope, key) != plaintext:
            raise StateError("backup verification failed")
        _publish(destination, envelope)
        validate(unseal(read_private(destination, MAX_BACKUP), key), release)
        final = validate(capture(root, database, release), release)
        if initial.entries != final.entries or initial.database_image != final.database_image:
            raise StateError("source changed during backup; startup remains inhibited")


def quarantine(source: Path, destination: Path, key_file: Path, release: str) -> None:
    """Authenticate and validate in memory; publish only ciphertext in a fresh directory.

    No plaintext tree, old grant, task, callback, or run record can be opened from
    this result. There is intentionally no activation or extraction command.
    """
    directory(source.parent)
    directory(destination.parent)
    directory(key_file.parent)
    _separate(destination, source.parent)
    _separate(destination, key_file.parent)
    key = _key(key_file)
    envelope = read_private(source, MAX_BACKUP)
    validate(unseal(envelope, key), release)
    # Reserve the destination exclusively. Interrupted publication remains quarantined:
    # there is never runnable state, even before the marker is created.
    destination.mkdir(mode=0o700)
    sync_directory(destination.parent)
    create_private(destination / QUARANTINE, b"sealed history only; activation unavailable\n")
    _publish(destination / "snapshot.talos-backup", envelope)
    create_private(destination / "verified", b"authenticated and checked; still quarantined\n")
