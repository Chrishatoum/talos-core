"""Content files named by their SHA-256 digest, so the database never holds content.

A file is written, synced and renamed into place before any row refers to it. Reads refuse
links and non-regular files and verify the digest, so a missing or altered file blocks the
work that needs it. Files are deleted, not securely erased.
"""

import contextlib
import hashlib
import os
import re
import secrets
import stat
from pathlib import Path

from talos import files
from talos.errors import StateError

MAX_CONTENT_BYTES = 1024 * 1024
_DIGEST = re.compile(r"[0-9a-f]{64}")
_TEMPORARY = ".tmp-"


def _checked(digest: str) -> str:
    if not isinstance(digest, str) or _DIGEST.fullmatch(digest) is None:
        raise StateError("a content digest is malformed")
    return digest


class ContentStore:
    def __init__(self, directory: Path) -> None:
        self._directory = directory

    def write(self, content: bytes) -> str:
        """Store ``content`` and return its digest. Repeating a write changes nothing."""
        if len(content) > MAX_CONTENT_BYTES:
            raise StateError("content is too large to store")
        digest = hashlib.sha256(content).hexdigest()
        if self.intact(digest):
            return digest
        temporary = self._directory / f"{_TEMPORARY}{secrets.token_hex(8)}"
        try:
            descriptor = os.open(
                temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600
            )
            try:
                files.write_all(descriptor, content)
            finally:
                os.close(descriptor)
            temporary.replace(self._directory / digest)
            files.sync_directory(self._directory)
        except OSError:
            with contextlib.suppress(OSError):
                temporary.unlink()
            raise StateError("content could not be written") from None
        return digest

    def read(self, digest: str) -> bytes:
        path = self._directory / _checked(digest)
        try:
            descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except OSError:
            raise StateError("content is missing or unreadable") from None
        try:
            if not stat.S_ISREG(os.fstat(descriptor).st_mode):
                raise StateError("content is not a regular file")
            chunks: list[bytes] = []
            total = 0
            while total <= MAX_CONTENT_BYTES:
                chunk = os.read(descriptor, MAX_CONTENT_BYTES + 1 - total)
                if not chunk:
                    break
                chunks.append(chunk)
                total += len(chunk)
            data = b"".join(chunks)
        except OSError:
            raise StateError("content is missing or unreadable") from None
        finally:
            os.close(descriptor)
        if len(data) > MAX_CONTENT_BYTES:
            raise StateError("content is too large")
        if hashlib.sha256(data).hexdigest() != digest:
            raise StateError("content has been altered")
        return data

    def intact(self, digest: str) -> bool:
        try:
            self.read(digest)
        except StateError:
            return False
        return True

    def remove(self, digest: str) -> None:
        path = self._directory / _checked(digest)
        try:
            path.unlink(missing_ok=True)
            files.sync_directory(self._directory)
        except OSError:
            raise StateError("content could not be removed") from None

    def digests(self) -> tuple[str, ...]:
        try:
            names = sorted(p.name for p in self._directory.iterdir())
        except OSError:
            raise StateError("the content directory could not be read") from None
        return tuple(name for name in names if _DIGEST.fullmatch(name))

    def remove_unfinished(self) -> None:
        """Delete temporary files left by an interrupted write."""
        try:
            for path in self._directory.iterdir():
                if path.name.startswith(_TEMPORARY):
                    path.unlink()
        except OSError:
            raise StateError("unfinished content could not be removed") from None
