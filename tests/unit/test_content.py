"""Content files named by digest: written durably, read back only if they still match."""

import hashlib
import os
import stat
from pathlib import Path

import pytest

from talos import files
from talos.errors import StateError
from talos.memory.content import MAX_CONTENT_BYTES, ContentStore

TEXT = b"synthetic content for the store"


@pytest.fixture
def store(tmp_path: Path) -> ContentStore:
    directory = tmp_path / "content"
    directory.mkdir(mode=0o700)
    return ContentStore(directory)


def digest_of(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def test_write_then_read(store: ContentStore) -> None:
    digest = store.write(TEXT)
    assert digest == digest_of(TEXT)
    assert store.read(digest) == TEXT
    assert store.intact(digest)
    assert store.digests() == (digest,)
    path = store._directory / digest
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_writing_twice_is_harmless(store: ContentStore) -> None:
    first = store.write(TEXT)
    assert store.write(TEXT) == first
    assert store.digests() == (first,)


def test_damaged_content_is_replaced_on_write(store: ContentStore) -> None:
    digest = store.write(TEXT)
    (store._directory / digest).write_bytes(b"altered")
    assert not store.intact(digest)
    assert store.write(TEXT) == digest
    assert store.read(digest) == TEXT


def test_missing_altered_linked_or_oversized_is_refused(
    store: ContentStore, tmp_path: Path
) -> None:
    digest = store.write(TEXT)
    other = store.write(b"another")
    path = store._directory / digest
    path.write_bytes(b"altered")
    with pytest.raises(StateError):
        store.read(digest)
    path.unlink()
    with pytest.raises(StateError):
        store.read(digest)
    assert not store.intact(digest)
    path.symlink_to(store._directory / other)
    with pytest.raises(StateError):
        store.read(digest)
    path.unlink()
    big = b"x" * (MAX_CONTENT_BYTES + 1)
    (store._directory / digest_of(big)).write_bytes(big)
    with pytest.raises(StateError):
        store.read(digest_of(big))
    with pytest.raises(StateError):
        store.write(big)
    os.mkfifo(store._directory / digest)
    with pytest.raises(StateError):
        store.read(digest)


@pytest.mark.parametrize("bad", ["../x", "", "A" * 64, "a" * 63, "a" * 65, "g" * 64])
def test_bad_digest_is_refused(store: ContentStore, bad: str) -> None:
    with pytest.raises(StateError):
        store.read(bad)
    with pytest.raises(StateError):
        store.remove(bad)
    assert not store.intact(bad)


def test_failed_write_leaves_no_final_file(
    store: ContentStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(descriptor: int, data: bytes) -> None:
        raise OSError

    monkeypatch.setattr(files, "write_all", fail)
    with pytest.raises(StateError):
        store.write(TEXT)
    assert list(store._directory.iterdir()) == []


def test_remove_unfinished_removes_only_temporaries(store: ContentStore) -> None:
    digest = store.write(TEXT)
    (store._directory / ".tmp-abc").write_bytes(b"half")
    store.remove_unfinished()
    assert [p.name for p in store._directory.iterdir()] == [digest]


def test_remove_deletes_and_is_repeatable(store: ContentStore) -> None:
    digest = store.write(TEXT)
    store.remove(digest)
    store.remove(digest)
    assert store.digests() == ()
