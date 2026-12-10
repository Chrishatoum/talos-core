"""The state database: opening, locking, migrating, transactions and constraints."""

import sqlite3
import stat
from collections.abc import Iterator
from pathlib import Path

import pytest

from talos.errors import ConflictError, StateError
from talos.memory.database import Database

ID = "a" * 32
ID2 = "c" * 32
DIGEST = "b" * 64
WHEN = "2026-12-04T10:00:00+00:00"
MARKER = "synthetic-marker-7f3"


@pytest.fixture
def state(tmp_path: Path) -> Path:
    root = tmp_path / "state"
    root.mkdir(mode=0o700)
    return root


@pytest.fixture
def db(state: Path) -> Iterator[Database]:
    database = Database.open(state)
    yield database
    database.close()


def migrations(tmp_path: Path, *sql: str) -> Path:
    directory = tmp_path / "migrations"
    directory.mkdir(exist_ok=True)
    for number, text in enumerate(sql, start=1):
        (directory / f"{number:04d}_step.sql").write_text(text)
    return directory


def raw(state: Path) -> sqlite3.Connection:
    return sqlite3.connect(state / "memory" / "talos.db")


def test_new_database_has_current_version(db: Database) -> None:
    assert db.version == 3
    assert db.pending == 0
    assert db.problems() == ()
    tables = {row[0] for row in db.query("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"goals", "tasks", "grants", "executions", "schema_migrations"} <= tables


def test_open_is_private(state: Path, db: Database) -> None:
    base = state / "memory"
    assert stat.S_IMODE(base.stat().st_mode) == 0o700
    assert stat.S_IMODE((base / "content").stat().st_mode) == 0o700
    for path in base.iterdir():
        if path.is_file():
            assert stat.S_IMODE(path.stat().st_mode) == 0o600, path.name


def test_second_open_is_refused(state: Path, db: Database) -> None:
    with pytest.raises(StateError, match="another TALOS process"):
        Database.open(state)
    db.close()
    Database.open(state).close()


def test_upgrade_keeps_data(state: Path, tmp_path: Path) -> None:
    first = migrations(tmp_path, "CREATE TABLE t (x INTEGER) STRICT;")
    database = Database.open(state, migrations=first)
    with database.transaction():
        database.execute("INSERT INTO t (x) VALUES (?)", (7,))
    database.close()
    second = migrations(
        tmp_path, "CREATE TABLE t (x INTEGER) STRICT;", "CREATE TABLE u (y INTEGER);"
    )
    database = Database.open(state, migrations=second)
    assert database.version == 2
    assert database.query("SELECT x FROM t") == [(7,)]
    database.close()


def test_failed_migration_changes_nothing(state: Path, tmp_path: Path) -> None:
    first = migrations(tmp_path, "CREATE TABLE t (x INTEGER) STRICT;")
    Database.open(state, migrations=first).close()
    broken = migrations(
        tmp_path,
        "CREATE TABLE t (x INTEGER) STRICT;",
        "CREATE TABLE u (y INTEGER); INSERT INTO nowhere VALUES (1);",
    )
    with pytest.raises(StateError):
        Database.open(state, migrations=broken)
    connection = raw(state)
    names = {r[0] for r in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    versions = connection.execute("SELECT version FROM schema_migrations").fetchall()
    connection.close()
    assert "u" not in names
    assert versions == [(1,)]


def test_newer_version_changed_checksum_and_gap_are_refused(state: Path, tmp_path: Path) -> None:
    two = migrations(tmp_path, "CREATE TABLE t (x INTEGER);", "CREATE TABLE u (y INTEGER);")
    Database.open(state, migrations=two).close()
    only_first = tmp_path / "older"
    only_first.mkdir()
    (only_first / "0001_step.sql").write_text("CREATE TABLE t (x INTEGER);")
    with pytest.raises(StateError, match="newer"):
        Database.open(state, migrations=only_first)
    changed = migrations(
        tmp_path, "CREATE TABLE t (x INTEGER); -- edited", "CREATE TABLE u (y INTEGER);"
    )
    with pytest.raises(StateError, match="changed"):
        Database.open(state, migrations=changed)
    gap = tmp_path / "gap"
    gap.mkdir()
    (gap / "0001_step.sql").write_text("CREATE TABLE t (x INTEGER);")
    (gap / "0003_step.sql").write_text("CREATE TABLE u (y INTEGER);")
    with pytest.raises(StateError, match="gaps"):
        Database.open(state, migrations=gap)
    connection = raw(state)
    connection.execute("DELETE FROM schema_migrations WHERE version = 1")
    connection.commit()
    connection.close()
    with pytest.raises(StateError, match="gaps"):
        Database.open(state, migrations=two)


def test_corrupt_database_is_refused_and_left_untouched(state: Path) -> None:
    Database.open(state).close()
    path = state / "memory" / "talos.db"
    path.write_bytes(b"this is not a database" * 200)
    before = path.read_bytes()
    with pytest.raises(StateError):
        Database.open(state)
    assert path.read_bytes() == before
    with pytest.raises(StateError):
        Database.open(state, migrate=False)
    assert path.read_bytes() == before


def test_broken_reference_is_refused(state: Path) -> None:
    Database.open(state).close()
    connection = raw(state)
    connection.execute("PRAGMA foreign_keys=OFF")
    connection.execute("INSERT INTO dependencies (task_id, depends_on) VALUES (?, ?)", (ID, ID2))
    connection.commit()
    connection.close()
    with pytest.raises(StateError, match="integrity"):
        Database.open(state)


@pytest.mark.parametrize("leftover", ["content", "-wal"])
def test_missing_database_beside_leftovers_is_refused(state: Path, leftover: str) -> None:
    Database.open(state).close()
    base = state / "memory"
    (base / "talos.db").unlink()
    if leftover == "content":
        (base / "content" / DIGEST).write_bytes(b"x")
    else:
        (base / "talos.db-wal").write_bytes(b"x")
    with pytest.raises(StateError, match="missing"):
        Database.open(state)
    assert not (base / "talos.db").exists()


def test_existing_empty_file_beside_content_is_refused(state: Path) -> None:
    Database.open(state).close()
    base = state / "memory"
    (base / "talos.db").unlink()
    (base / "talos.db").write_bytes(b"")
    (base / "content" / DIGEST).write_bytes(b"x")
    with pytest.raises(StateError, match="missing"):
        Database.open(state)


def test_check_mode_creates_nothing(state: Path) -> None:
    with pytest.raises(StateError):
        Database.open(state, migrate=False)
    assert list(state.iterdir()) == []
    Database.open(state).close()
    before = sorted(p.name for p in (state / "memory").iterdir())
    checked = Database.open(state, migrate=False)
    assert checked.version == 3
    checked.close()
    assert sorted(p.name for p in (state / "memory").iterdir()) == before


def test_settings(db: Database) -> None:
    assert db.query("PRAGMA journal_mode") == [("wal",)]
    assert db.query("PRAGMA foreign_keys") == [(1,)]
    assert db.query("PRAGMA synchronous") == [(2,)]
    assert db.query("PRAGMA fullfsync") == [(1,)]
    assert db.query("PRAGMA checkpoint_fullfsync") == [(1,)]
    assert db.query("PRAGMA secure_delete") == [(1,)]


def test_nested_failure_rolls_back_everything(db: Database) -> None:
    with pytest.raises(StateError, match="cancelled"), db.transaction():
        db.execute("INSERT INTO content (digest, size) VALUES (?, 1)", (DIGEST,))
        try:
            with db.transaction():
                raise ValueError
        except ValueError:
            pass
    assert db.query("SELECT count(*) FROM content") == [(0,)]


def test_nested_blocks_join_the_outer_transaction(db: Database) -> None:
    with db.transaction():
        with db.transaction():
            db.execute("INSERT INTO content (digest, size) VALUES (?, 1)", (DIGEST,))
        db.execute("INSERT INTO content (digest, size) VALUES (?, 2)", ("d" * 64,))
    assert db.query("SELECT count(*) FROM content") == [(2,)]


def test_write_outside_a_transaction_is_refused(db: Database) -> None:
    with pytest.raises(StateError):
        db.execute("INSERT INTO content (digest, size) VALUES (?, 1)", (DIGEST,))


def test_commit_failure_leaves_nothing(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(self: Database, connection: sqlite3.Connection) -> None:
        raise sqlite3.OperationalError("disk full")

    monkeypatch.setattr(Database, "_commit", fail)
    with pytest.raises(StateError), db.transaction():
        db.execute("INSERT INTO content (digest, size) VALUES (?, 1)", (DIGEST,))
    monkeypatch.undo()
    assert db.query("SELECT count(*) FROM content") == [(0,)]
    with db.transaction():
        db.execute("INSERT INTO content (digest, size) VALUES (?, 1)", (DIGEST,))


def test_cancellation_inside_a_transaction_rolls_back(db: Database) -> None:
    with pytest.raises(KeyboardInterrupt), db.transaction():
        db.execute("INSERT INTO content (digest, size) VALUES (?, 1)", (DIGEST,))
        raise KeyboardInterrupt
    assert db.query("SELECT count(*) FROM content") == [(0,)]


def test_errors_carry_no_values(db: Database) -> None:
    with pytest.raises(ConflictError) as caught, db.transaction():
        db.execute("INSERT INTO content (digest, size) VALUES (?, ?)", (MARKER, 1))
    error: BaseException | None = caught.value
    while error is not None:
        assert MARKER not in str(error)
        assert MARKER not in repr(error.args)
        error = error.__cause__ or error.__context__
    assert caught.value.__suppress_context__


def test_old_sqlite_is_refused(state: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sqlite3, "sqlite_version_info", (3, 36, 0))
    with pytest.raises(StateError, match=r"3\.37"):
        Database.open(state)


def test_data_survives_reopen(state: Path) -> None:
    database = Database.open(state)
    with database.transaction():
        database.execute("INSERT INTO content (digest, size) VALUES (?, 1)", (DIGEST,))
    database.close()
    database = Database.open(state)
    assert database.query("SELECT digest FROM content") == [(DIGEST,)]
    database.close()


# One refused row per CHECK family and unique index. Each starts from a valid parent row.

LABEL = ("classification", "domains", "categories")


def setup_parents(db: Database) -> None:
    with db.transaction():
        db.execute("INSERT INTO content (digest, size) VALUES (?, 1)", (DIGEST,))
        db.execute(
            "INSERT INTO goals (goal_id, owner_id, domain, priority, classification, domains,"
            " categories, text_digest, created_at) VALUES (?, 'me', 'university', 1, NULL,"
            " 'university', 'deadlines', ?, ?)",
            (ID, DIGEST, WHEN),
        )
        db.execute(
            "INSERT INTO tasks (task_id, goal_id, role, classification, domains, categories,"
            " requirements_digest, criteria_digest, state, attempt_budget, created_at, ended_at)"
            " VALUES (?, ?, 'writer', NULL, 'university', 'deadlines', ?, ?, 'pending', 1, ?,"
            " NULL)",
            (ID, ID, DIGEST, DIGEST, WHEN),
        )
        db.execute(
            "INSERT INTO decisions (task_id, allowed, reason, destination_id, purpose, decided_at)"
            " VALUES (?, 1, 'allowed', 'fake', 'execution', ?)",
            (ID, WHEN),
        )


BAD_ROWS = [
    ("INSERT INTO content (digest, size) VALUES ('X', 1)", ()),
    ("INSERT INTO content (digest, size) VALUES (?, -1)", ("e" * 64,)),
    ("INSERT INTO content (digest, size, removed_at) VALUES (?, 1, 'x')", ("e" * 64,)),
    (
        "INSERT INTO goals (goal_id, owner_id, domain, priority, domains, categories,"
        " text_digest, created_at) VALUES (?, 'me', 'university', 10, 'a', 'b', ?, ?)",
        (ID2, DIGEST, WHEN),
    ),
    (
        "INSERT INTO goals (goal_id, owner_id, domain, priority, classification, domains,"
        " categories, text_digest, created_at) VALUES (?, 'me', 'university', 1, 'secret', 'a',"
        " 'b', ?, ?)",
        (ID2, DIGEST, WHEN),
    ),
    (
        "INSERT INTO goals (goal_id, owner_id, domain, priority, domains, categories,"
        " text_digest, created_at) VALUES (?, 'Me', 'university', 1, 'a', 'b', ?, ?)",
        (ID2, DIGEST, WHEN),
    ),
    (
        "INSERT INTO goals (goal_id, owner_id, domain, priority, domains, categories,"
        " text_digest, created_at) VALUES (?, 'me', 'university', 1, 'a', 'b', ?, ?)",
        (ID2, "f" * 64, WHEN),
    ),
    (
        "INSERT INTO tasks (task_id, goal_id, role, domains, categories, requirements_digest,"
        " criteria_digest, state, attempt_budget, created_at) VALUES (?, ?, 'w', 'a', 'b', ?, ?,"
        " 'bogus', 1, ?)",
        (ID2, ID, DIGEST, DIGEST, WHEN),
    ),
    (
        "INSERT INTO tasks (task_id, goal_id, role, domains, categories, requirements_digest,"
        " criteria_digest, state, attempt_budget, created_at) VALUES (?, ?, 'w', 'a', 'b', ?, ?,"
        " 'pending', 11, ?)",
        (ID2, ID, DIGEST, DIGEST, WHEN),
    ),
    (
        "INSERT INTO tasks (task_id, goal_id, role, domains, categories, requirements_digest,"
        " criteria_digest, state, attempt_budget, created_at) VALUES (?, ?, 'w', 'a', 'b', ?, ?,"
        " 'draft_ready', 1, ?)",
        (ID2, ID, DIGEST, DIGEST, WHEN),
    ),
    ("INSERT INTO dependencies (task_id, depends_on) VALUES (?, ?)", (ID, ID)),
    (
        "INSERT INTO grants (grant_id, kind, domain, category, purpose, destination_id,"
        " expires_at, content_digest, state, changed_at) VALUES ('g', 'exact', 'a', 'b',"
        " 'execution', 'fake', ?, NULL, 'usable', ?)",
        (WHEN, WHEN),
    ),
    (
        "INSERT INTO grants (grant_id, kind, domain, category, purpose, destination_id,"
        " expires_at, content_digest, state, changed_at) VALUES ('g', 'standing', 'a', 'b',"
        " 'execution', 'fake', ?, ?, 'usable', ?)",
        (WHEN, DIGEST, WHEN),
    ),
    (
        "INSERT INTO grants (grant_id, kind, domain, category, purpose, destination_id,"
        " expires_at, state, changed_at) VALUES ('g', 'standing', 'a', 'b', 'spying', 'fake',"
        " ?, 'usable', ?)",
        (WHEN, WHEN),
    ),
    (
        "INSERT INTO grants (grant_id, kind, domain, category, purpose, destination_id,"
        " expires_at, state, changed_at) VALUES ('g', 'standing', 'a', 'b', 'execution', 'fake',"
        " ?, 'maybe', ?)",
        (WHEN, WHEN),
    ),
    (
        "INSERT INTO decisions (task_id, allowed, reason, decided_at) VALUES (?, 1, 'local_only',"
        " ?)",
        (ID, WHEN),
    ),
    (
        "INSERT INTO decisions (task_id, allowed, reason, decided_at) VALUES (?, 0, 'free text',"
        " ?)",
        (ID, WHEN),
    ),
    (
        "INSERT INTO executions (execution_id, task_id, attempt, destination_id, decision_id,"
        " state, status, dropped_events, started_at) VALUES (?, ?, 1, 'fake', 1, 'finished',"
        " NULL, 0, ?)",
        (ID, ID, WHEN),
    ),
    (
        "INSERT INTO executions (execution_id, task_id, attempt, destination_id, decision_id,"
        " state, dropped_events, started_at, ended_at) VALUES (?, ?, 1, 'fake', 1, 'calling',"
        " 0, ?, ?)",
        (ID, ID, WHEN, WHEN),
    ),
    (
        "INSERT INTO executions (execution_id, task_id, attempt, destination_id, decision_id,"
        " state, dropped_events, started_at) VALUES (?, ?, 0, 'fake', 1, 'calling', 0, ?)",
        (ID, ID, WHEN),
    ),
]


@pytest.mark.parametrize("index", range(len(BAD_ROWS)))
def test_constraint_refuses_the_row(db: Database, index: int) -> None:
    setup_parents(db)
    sql, parameters = BAD_ROWS[index]
    with pytest.raises(ConflictError), db.transaction():
        db.execute(sql, parameters)


def test_unique_attempt_and_single_open_execution(db: Database) -> None:
    setup_parents(db)
    insert = (
        "INSERT INTO executions (execution_id, task_id, attempt, destination_id, decision_id,"
        " state, dropped_events, started_at) VALUES (?, ?, ?, 'fake', 1, 'calling', 0, ?)"
    )
    with db.transaction():
        db.execute(insert, (ID, ID, 1, WHEN))
    with pytest.raises(ConflictError), db.transaction():
        db.execute(insert, (ID2, ID, 1, WHEN))
    with pytest.raises(ConflictError), db.transaction():
        db.execute(insert, (ID2, ID, 2, WHEN))
    with db.transaction():
        db.execute(
            "UPDATE executions SET state='interrupted', ended_at=? WHERE execution_id=?",
            (WHEN, ID),
        )
        db.execute(insert, (ID2, ID, 2, WHEN))


def test_event_sequence_and_artifact_constraints(db: Database) -> None:
    setup_parents(db)
    with db.transaction():
        db.execute(
            "INSERT INTO executions (execution_id, task_id, attempt, destination_id, decision_id,"
            " state, dropped_events, started_at) VALUES (?, ?, 1, 'fake', 1, 'calling', 0, ?)",
            (ID, ID, WHEN),
        )
        db.execute(
            "INSERT INTO execution_events (execution_id, sequence, kind) VALUES (?, 0, 'started')",
            (ID,),
        )
    for sql in (
        "INSERT INTO execution_events (execution_id, sequence, kind) VALUES (?, 0, 'started')",
        "INSERT INTO execution_events (execution_id, sequence, kind) VALUES (?, 1, 'text')",
        "INSERT INTO execution_events (execution_id, sequence, kind, output_bytes) VALUES"
        " (?, 1, 'output', -1)",
        "INSERT INTO observations (execution_id, destination_id, observed_at, input_tokens)"
        " VALUES (?, 'fake', 'x', NULL)",
        "INSERT INTO observations (execution_id, destination_id, observed_at, input_tokens)"
        " VALUES (?, 'fake', '2026-12-04T10:00:00+00:00', -5)",
    ):
        with pytest.raises(ConflictError), db.transaction():
            db.execute(sql, (ID,))


def spend_a_grant(state: Path) -> None:
    database = Database.open(state)
    with database.transaction():
        database.execute(
            "INSERT INTO grants (grant_id, kind, domain, category, purpose, destination_id,"
            " expires_at, state, changed_at) VALUES ('g1', 'standing', 'a', 'b', 'execution',"
            " 'fake', ?, 'spent', ?)",
            (WHEN, WHEN),
        )
    database.close()


def test_deleted_database_is_refused_even_with_no_other_files(state: Path) -> None:
    spend_a_grant(state)
    base = state / "memory"
    assert list(base.iterdir())  # clean shutdown leaves no -wal or content file
    (base / "talos.db").unlink()
    with pytest.raises(StateError, match="missing"):
        Database.open(state)
    assert not (base / "talos.db").exists()


@pytest.mark.parametrize("damage", ["empty", "tables_dropped"])
def test_emptied_database_is_refused(state: Path, damage: str) -> None:
    spend_a_grant(state)
    path = state / "memory" / "talos.db"
    if damage == "empty":
        path.write_bytes(b"")
    else:
        connection = raw(state)
        connection.execute("DROP TABLE schema_migrations")
        connection.commit()
        connection.close()
    with pytest.raises(StateError, match="missing"):
        Database.open(state)


def test_first_open_that_never_finished_can_be_retried(state: Path, tmp_path: Path) -> None:
    broken = migrations(tmp_path, "CREATE TABLE nowhere (")
    with pytest.raises(StateError):
        Database.open(state, migrations=broken)
    assert not (state / "memory" / "initialized").exists()
    Database.open(state).close()


def test_unexpected_file_error_is_translated(state: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import os

    real = os.open

    def deny(path: object, flags: int, mode: int = 0o777, **kw: object) -> int:
        if str(path).endswith("talos.db"):
            raise PermissionError(str(path))
        return real(path, flags, mode, **kw)  # type: ignore[arg-type]

    monkeypatch.setattr(os, "open", deny)
    with pytest.raises(StateError) as caught:
        Database.open(state)
    assert str(state) not in str(caught.value)


def test_check_mode_leaves_a_rollback_journal_database_unchanged(state: Path) -> None:
    Database.open(state).close()
    connection = raw(state)
    assert connection.execute("PRAGMA journal_mode=DELETE").fetchall() == [("delete",)]
    connection.close()
    base = state / "memory"
    before = {p.name: p.read_bytes() for p in base.iterdir() if p.is_file()}
    checked = Database.open(state, migrate=False)
    assert checked.version == 3
    assert checked.problems() == ()
    with pytest.raises(StateError):
        checked.execute("DELETE FROM content")
    checked.close()
    after = {p.name: p.read_bytes() for p in base.iterdir() if p.is_file()}
    assert after == before
    connection = raw(state)
    assert connection.execute("PRAGMA journal_mode").fetchall() == [("delete",)]
    connection.close()


def test_check_mode_cannot_write(state: Path) -> None:
    Database.open(state).close()
    checked = Database.open(state, migrate=False)
    try:
        with pytest.raises(StateError), checked.transaction():
            checked.execute("INSERT INTO content (digest, size) VALUES (?, 1)", (DIGEST,))
    finally:
        checked.close()


def test_check_mode_reads_an_unclean_log(state: Path) -> None:
    """After an unclean stop committed data may still be in the log; check must see it."""
    Database.open(state).close()
    keeper = raw(state)
    keeper.execute("PRAGMA wal_autocheckpoint=0")
    keeper.execute("INSERT INTO content (digest, size) VALUES (?, 1)", (DIGEST,))
    keeper.commit()
    assert (state / "memory" / "talos.db-wal").stat().st_size > 0
    checked = Database.open(state, migrate=False)
    try:
        assert checked.query("SELECT digest FROM content") == [(DIGEST,)]
    finally:
        checked.close()
        keeper.close()
