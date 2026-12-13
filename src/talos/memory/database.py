"""The state database: open, lock, migrate, transactions and integrity checks.

This is the only module that imports ``sqlite3``. Errors carry fixed messages and are raised
``from None`` so that no stored value can reach an exception, a log or a traceback.
A damaged, unknown or partly missing database stops TALOS: nothing is repaired or recreated.
"""

import contextlib
import fcntl
import hashlib
import os
import re
import sqlite3
import threading
from collections.abc import Iterator, Sequence
from contextlib import AbstractContextManager, contextmanager
from datetime import UTC, datetime
from pathlib import Path

from talos import files
from talos.errors import ConflictError, StateError
from talos.files import ensure_private_directory
from talos.state_guard import require_active_state

MIGRATIONS = Path(__file__).parent / "migrations"
MINIMUM_SQLITE = (3, 37, 0)
_FILE_NAME = re.compile(r"^(\d{4})_[a-z0-9_]+\.sql$")
_SETTINGS = (
    "PRAGMA journal_mode=WAL",
    "PRAGMA foreign_keys=ON",
    "PRAGMA synchronous=FULL",
    "PRAGMA fullfsync=ON",
    "PRAGMA checkpoint_fullfsync=ON",
    "PRAGMA secure_delete=ON",
)
_SIDECARS = ("-wal", "-shm", "-journal")
_FOREIGN_KEYS_OFF = "-- talos: foreign-keys-off"
_MARKER = "initialized"
"""Written once the first migration has committed. Its presence means a database existed."""


def _migration_files(directory: Path) -> list[tuple[int, str, str]]:
    """(version, checksum, sql) in order. Raises if numbering has a gap."""
    found: list[tuple[int, str, str]] = []
    try:
        names = sorted(p.name for p in directory.iterdir())
        for name in names:
            match = _FILE_NAME.match(name)
            if match is None:
                continue
            data = (directory / name).read_bytes()
            found.append((int(match.group(1)), hashlib.sha256(data).hexdigest(), data.decode()))
    except (OSError, UnicodeDecodeError):
        raise StateError("the migrations could not be read") from None
    if [v for v, _, _ in found] != list(range(1, len(found) + 1)):
        raise StateError("the migrations are not numbered without gaps")
    return found


def _statements(sql: str) -> Iterator[str]:
    pending = ""
    for line in sql.splitlines(keepends=True):
        pending += line
        if sqlite3.complete_statement(pending):
            if pending.strip():
                yield pending
            pending = ""
    if pending.strip() and not all(
        part.strip().startswith("--") or not part.strip() for part in pending.splitlines()
    ):
        raise StateError("a migration ends inside a statement")


class Database:
    """One open state database, exclusively owned by this process. Use ``open``."""

    def __init__(
        self, connection: sqlite3.Connection, lock: int, migrations: list[tuple[int, str, str]]
    ) -> None:
        self._connection: sqlite3.Connection | None = connection
        self._lock: int | None = lock
        self._files = migrations
        self._guard = threading.RLock()
        self._depth = 0
        self._poisoned = False
        self._version = 0
        self._applied = 0

    @classmethod
    def open(
        cls, state_root: Path, *, migrate: bool = True, migrations: Path = MIGRATIONS
    ) -> "Database":
        require_active_state(state_root)
        if sqlite3.sqlite_version_info < MINIMUM_SQLITE:
            raise StateError("SQLite 3.37 or newer is required")
        files = _migration_files(migrations)
        base = state_root / "memory"
        path = base / "talos.db"
        try:
            if migrate:
                if not ensure_private_directory(base) or not ensure_private_directory(
                    base / "content"
                ):
                    raise StateError("the state directory must be private and owned by this user")
            elif not base.is_dir() or not path.is_file():
                raise StateError("there is no state database")
            flags = os.O_RDWR | os.O_NOFOLLOW | (os.O_CREAT if migrate else 0)
            lock = os.open(base / "lock", flags, 0o600)
        except OSError:
            raise StateError("the state database could not be opened") from None
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(lock)
            raise StateError("another TALOS process holds the state database") from None
        connection: sqlite3.Connection | None = None
        try:
            require_active_state(state_root)
            existed = path.exists()
            if migrate and not existed:
                cls._refuse_leftovers(base, path, existed=False)
                descriptor = os.open(
                    path, os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600
                )
                os.close(descriptor)
            connection = sqlite3.connect(
                f"file:{path.as_posix().replace('?', '%3f').replace('#', '%23')}"
                f"?{cls._open_mode(path, migrate=migrate)}",
                uri=True,
                isolation_level=None,
                check_same_thread=False,
            )
            database = cls(connection, lock, files)
            database._start(base, path, migrate=migrate, existed=existed)
        except BaseException as error:
            if connection is not None:
                with contextlib.suppress(sqlite3.Error):
                    connection.close()
            os.close(lock)
            if isinstance(error, sqlite3.Error | OSError):
                raise StateError("the state database could not be opened") from None
            raise
        return database

    @staticmethod
    def _open_mode(path: Path, *, migrate: bool) -> str:
        """Read-write to migrate; otherwise read-only and creating nothing.

        A cleanly closed database is entirely in its main file and is read as immutable,
        which needs no sidecar files (TALOS's lock rules out a concurrent writer). After an
        unclean stop its log is still present and must be read too, so it is opened
        read-only; SQLite may then update the existing shared-memory index.
        """
        if migrate:
            return "mode=rw"
        if path.with_name(path.name + "-wal").exists():
            return "mode=ro"
        return "mode=ro&immutable=1"

    @staticmethod
    def _refuse_leftovers(base: Path, path: Path, *, existed: bool) -> None:
        """A database that is empty or missing must not be set up beside what it once held."""
        try:
            content = any((base / "content").iterdir())
            sidecars = not existed and any(
                path.with_name(path.name + suffix).exists() for suffix in _SIDECARS
            )
            marker = (base / _MARKER).exists()
        except OSError:
            raise StateError("the state directory could not be inspected") from None
        if content or sidecars or marker:
            raise StateError("the state database is missing but its files remain")

    def _start(self, base: Path, path: Path, *, migrate: bool, existed: bool) -> None:
        connection = self._conn()
        # Inspection opens read-only and leaves the journal mode as it is.
        for setting in _SETTINGS if migrate else _SETTINGS[1:]:
            connection.execute(setting).fetchall()
        applied = self._applied_migrations()
        if not applied and migrate and existed:
            self._refuse_leftovers(base, path, existed=True)
        newest = len(self._files)
        if [v for v, _ in applied] != list(range(1, len(applied) + 1)):
            raise StateError("the applied migrations are not numbered without gaps")
        if len(applied) > newest:
            raise StateError("the state database is newer than this TALOS")
        for version, checksum in applied:
            if self._files[version - 1][1] != checksum:
                raise StateError("an applied migration has changed")
        if migrate:
            for version, checksum, sql in self._files[len(applied) :]:
                self._apply(version, checksum, sql)
            applied = self._applied_migrations()
        elif not applied:
            raise StateError("there is no state database")
        self._version = len(applied)
        self._applied = len(applied)
        if migrate:
            self._mark_initialized(base)
        if self.problems():
            raise StateError("the state database failed its integrity check")

    @staticmethod
    def _mark_initialized(base: Path) -> None:
        marker = base / _MARKER
        try:
            descriptor = os.open(marker, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
            try:
                files.sync(descriptor)
            finally:
                os.close(descriptor)
            files.sync_directory(base)
        except OSError:
            raise StateError("the state database could not be marked as initialized") from None

    def _applied_migrations(self) -> list[tuple[int, str]]:
        connection = self._conn()
        table = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'schema_migrations'"
        ).fetchone()
        if table is None:
            return []
        rows = connection.execute(
            "SELECT version, checksum FROM schema_migrations ORDER BY version"
        ).fetchall()
        return [(int(v), str(c)) for v, c in rows]

    def _apply(self, version: int, checksum: str, sql: str) -> None:
        if not sql.startswith(_FOREIGN_KEYS_OFF + "\n"):
            self._apply_in_transaction(version, checksum, sql)
            return
        # SQLite ignores this switch inside a transaction, so it is set before one opens, and
        # restored whatever happens. References are checked before the commit.
        connection = self._conn()
        with self._translated():
            connection.execute("PRAGMA foreign_keys=OFF")
        try:
            self._apply_in_transaction(version, checksum, sql, check_references=True)
        finally:
            with self._translated():
                connection.execute("PRAGMA foreign_keys=ON")

    def _apply_in_transaction(
        self, version: int, checksum: str, sql: str, *, check_references: bool = False
    ) -> None:
        with self.transaction():
            self.execute(
                "CREATE TABLE IF NOT EXISTS schema_migrations ("
                "version INTEGER PRIMARY KEY CHECK (version >= 1), "
                "checksum TEXT NOT NULL CHECK (length(checksum) = 64), "
                "applied_at TEXT NOT NULL) STRICT"
            )
            for statement in _statements(sql):
                self.execute(statement)
            self.execute(
                "INSERT INTO schema_migrations (version, checksum, applied_at) VALUES (?, ?, ?)",
                (version, checksum, datetime.now(UTC).isoformat()),
            )
            if check_references and self.query("PRAGMA foreign_key_check"):
                raise StateError("a migration left a record that refers to one that does not exist")

    @property
    def version(self) -> int:
        """The newest applied migration."""
        return self._version

    @property
    def pending(self) -> int:
        """Migrations this TALOS knows that the database has not applied."""
        return len(self._files) - self._applied

    def _conn(self) -> sqlite3.Connection:
        if self._connection is None:
            raise StateError("the state database is closed")
        return self._connection

    @contextmanager
    def _translated(self) -> Iterator[None]:
        try:
            yield
        except sqlite3.IntegrityError:
            raise ConflictError("the state database refused the change") from None
        except sqlite3.Error:
            raise StateError("the state database failed") from None

    def transaction(self, *, outermost: bool = False) -> AbstractContextManager[None]:
        """A transaction, joining one already open in this thread.

        With ``outermost=True`` joining is refused, so the block's changes are committed when
        it ends. Use it wherever something irreversible follows the commit.
        """
        return self._transaction(require_outermost=outermost)

    @contextmanager
    def _transaction(self, *, require_outermost: bool) -> Iterator[None]:
        with self._guard:
            connection = self._conn()
            if require_outermost and self._depth > 0:
                raise StateError("this step must commit on its own, outside any transaction")
            outermost = self._depth == 0
            if outermost:
                self._poisoned = False
                with self._translated():
                    connection.execute("BEGIN IMMEDIATE")
            self._depth += 1
            try:
                yield
            except BaseException:
                self._poisoned = True
                self._depth -= 1
                if outermost:
                    self._rollback(connection)
                raise
            self._depth -= 1
            if not outermost:
                return
            if self._poisoned:
                self._rollback(connection)
                raise StateError("a failed step cancelled the whole transaction")
            try:
                with self._translated():
                    self._commit(connection)
            except BaseException:
                self._rollback(connection)
                raise

    def _commit(self, connection: sqlite3.Connection) -> None:
        connection.execute("COMMIT")

    @staticmethod
    def _rollback(connection: sqlite3.Connection) -> None:
        with contextlib.suppress(sqlite3.Error):
            connection.execute("ROLLBACK")

    def execute(self, sql: str, parameters: Sequence[object] = ()) -> int:
        """Run one write inside a transaction. Returns the rows changed."""
        with self._guard:
            if self._depth == 0:
                raise StateError("a write needs a transaction")
            with self._translated():
                return self._conn().execute(sql, tuple(parameters)).rowcount

    def query(self, sql: str, parameters: Sequence[object] = ()) -> list[tuple[object, ...]]:
        with self._guard, self._translated():
            return self._conn().execute(sql, tuple(parameters)).fetchall()

    def problems(self) -> tuple[str, ...]:
        """Fixed descriptions of what the integrity and reference checks found."""
        found: list[str] = []
        with self._guard, self._translated():
            connection = self._conn()
            rows = connection.execute("PRAGMA integrity_check").fetchall()
            if rows != [("ok",)]:
                found.append("the database file is damaged")
            if connection.execute("PRAGMA foreign_key_check").fetchall():
                found.append("a record refers to one that does not exist")
        return tuple(found)

    def snapshot_image(self, max_bytes: int) -> bytes:
        """Consistent standalone image for offline verification, with no disk staging."""
        with self._guard, self._translated():
            pages = int(self._conn().execute("PRAGMA page_count").fetchone()[0])
            page_size = int(self._conn().execute("PRAGMA page_size").fetchone()[0])
            if pages * page_size > max_bytes:
                raise StateError("snapshot database exceeds the offline size limit")
            copy = sqlite3.connect(":memory:")
            try:
                self._conn().backup(copy)
                return copy.serialize()
            finally:
                copy.close()

    def close(self) -> None:
        with self._guard:
            connection, self._connection = self._connection, None
            lock, self._lock = self._lock, None
        if connection is not None:
            with contextlib.suppress(sqlite3.Error):
                connection.close()
        if lock is not None:
            os.close(lock)


def inspect_image(image: bytes) -> tuple[int, tuple[str, ...]]:
    """Inspect an authenticated backup image in memory; never return an active database.

    WAL images have persistent WAL header flags. A backup into an in-memory database
    has no WAL file: use rollback header flags for deserialize's in-memory pager.
    The source image and retained raw state are never changed.
    """
    connection = sqlite3.connect(":memory:")
    try:
        if len(image) < 100 or image[:16] != b"SQLite format 3\x00":
            raise StateError("snapshot database is invalid")
        connection.deserialize(image[:18] + b"\x01\x01" + image[20:])
        connection.execute("PRAGMA query_only=ON")
        if connection.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise StateError("snapshot database is damaged")
        if connection.execute("PRAGMA foreign_key_check").fetchall():
            raise StateError("snapshot database references are damaged")
        applied = connection.execute(
            "SELECT version, checksum FROM schema_migrations ORDER BY version"
        ).fetchall()
        expected = [(v, checksum) for v, checksum, _ in _migration_files(MIGRATIONS)]
        if applied != expected:
            raise StateError("snapshot schema does not match this release")
        rows = connection.execute("SELECT digest FROM content WHERE removed_at IS NULL").fetchall()
        return len(applied), tuple(str(row[0]) for row in rows)
    except sqlite3.Error:
        raise StateError("snapshot database could not be inspected") from None
    finally:
        connection.close()
