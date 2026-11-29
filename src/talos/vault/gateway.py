"""The only code path that reads vault content and hands it to a recipient.

Files are read into trusted process memory so that Sentinel can judge the exact bytes.
The same immutable bytes are delivered only if the whole request is allowed.
"""

import os
import stat
import unicodedata
from collections.abc import Mapping, Sequence
from pathlib import PurePosixPath
from typing import Protocol

from talos.errors import ContextAccessError, TalosError
from talos.models import ContentItem, ContentLabel, DisclosureRequest, Purpose, TaskScope
from talos.sentinel.authorizer import DisclosureAuthorizer
from talos.sentinel.policy import Decision
from talos.sentinel.roots import StorageRoots

MAX_FILE_BYTES = 1024 * 1024
MAX_ITEMS = 32


class Recipient(Protocol):
    def receive(self, items: tuple[ContentItem, ...]) -> None: ...


class DisclosureDeniedError(TalosError):
    def __init__(self, decision: Decision) -> None:
        super().__init__(f"disclosure denied: {decision.reason.value}")
        self.decision = decision


class VaultReader:
    """Loads listed files as labelled, immutable items. Loading authorizes nothing."""

    def __init__(self, roots: StorageRoots, manifest: Mapping[str, ContentLabel]) -> None:
        _check_manifest(manifest)
        self._root = roots.vault
        info = roots.vault.lstat()
        self._root_identity = (info.st_dev, info.st_ino)
        self._manifest = dict(manifest)

    def load(self, paths: Sequence[str]) -> tuple[ContentItem, ...]:
        if not 0 < len(paths) <= MAX_ITEMS:
            raise ContextAccessError(f"number of items must be between 1 and {MAX_ITEMS}")
        if len(set(paths)) != len(paths):
            raise ContextAccessError("a file is listed more than once")
        return tuple(self._read(path) for path in paths)

    def _read(self, path: str) -> ContentItem:
        label = self._manifest.get(path)
        if label is None:
            raise ContextAccessError("file is not listed in the manifest")
        try:
            content = self._read_contained(PurePosixPath(path).parts)
        except OSError:
            # Suppress the cause: operating system errors include file names.
            raise ContextAccessError("file could not be read safely") from None
        return ContentItem(label=label, content=content)

    def _read_contained(self, parts: tuple[str, ...]) -> bytes:
        """Walk from the vault root one component at a time, never following symlinks."""
        directory_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        current = os.open(self._root, directory_flags)
        try:
            root = os.fstat(current)
            if (root.st_dev, root.st_ino) != self._root_identity:
                raise ContextAccessError("vault root changed after validation")
            for part in parts[:-1]:
                following = os.open(part, directory_flags, dir_fd=current)
                os.close(current)
                current = following
            # O_NONBLOCK stops a FIFO from hanging the open; the type is checked next.
            descriptor = os.open(
                parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=current
            )
        finally:
            os.close(current)
        # closefd=False and an explicit close: fdopen rejects directories without closing them.
        try:
            info = os.fstat(descriptor)
            if not stat.S_ISREG(info.st_mode):
                raise ContextAccessError("only regular files can be read")
            if info.st_nlink != 1:
                raise ContextAccessError("hard-linked files are refused")
            if info.st_dev != self._root_identity[0]:
                raise ContextAccessError("file is on a different filesystem than the vault")
            with os.fdopen(descriptor, "rb", closefd=False) as handle:
                content = handle.read(MAX_FILE_BYTES + 1)
        finally:
            os.close(descriptor)
        if len(content) > MAX_FILE_BYTES:
            raise ContextAccessError("file is too large")
        return content


class ContextGateway:
    """``recipients`` is trusted wiring: it binds each destination id to its transport."""

    def __init__(
        self,
        roots: StorageRoots,
        manifest: Mapping[str, ContentLabel],
        authorizer: DisclosureAuthorizer,
        recipients: Mapping[str, Recipient],
    ) -> None:
        self._vault = VaultReader(roots, manifest)
        self._authorizer = authorizer
        self._recipients = dict(recipients)

    def deliver(
        self,
        paths: Sequence[str],
        *,
        destination_id: str,
        purpose: Purpose,
        scope: TaskScope,
    ) -> Decision:
        """Read the listed files, authorize them for this destination, then send them."""
        recipient = self._recipients.get(destination_id)
        if recipient is None:
            raise ContextAccessError("no recipient is wired for this destination")
        items = self._vault.load(paths)
        decision = self._authorizer.authorize(
            DisclosureRequest(
                items=items, destination_id=destination_id, purpose=purpose, scope=scope
            )
        )
        if not decision.allowed:
            raise DisclosureDeniedError(decision)
        recipient.receive(items)
        return decision


def _check_manifest(manifest: Mapping[str, ContentLabel]) -> None:
    """Keys must be canonical relative paths that cannot alias one another."""
    seen: set[str] = set()
    for key in manifest:
        parts = PurePosixPath(key).parts
        canonical = (
            bool(parts)
            and PurePosixPath(key).as_posix() == key
            and not key.startswith("/")
            and "\\" not in key
            and "\x00" not in key
            and not any(part.startswith(".") for part in parts)
        )
        if not canonical:
            raise ContextAccessError("manifest contains a non-canonical path")
        folded = unicodedata.normalize("NFC", unicodedata.normalize("NFD", key).casefold())
        if folded in seen:
            raise ContextAccessError("manifest contains paths that alias one another")
        seen.add(folded)
