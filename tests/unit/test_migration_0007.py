"""Migration 0007: messaging rows hold ids, closed values, counts and times only."""

import shutil
from pathlib import Path

import pytest

from talos.errors import ConflictError
from talos.memory.database import MIGRATIONS, Database

AT = "2026-12-13T20:30:00+01:00"


def _open(tmp_path: Path) -> Database:
    state = tmp_path / "state"
    state.mkdir(mode=0o700, exist_ok=True)
    return Database.open(state)


def test_0007_keeps_existing_receipts_as_ids_only(tmp_path: Path) -> None:
    database = _open(tmp_path)
    try:
        assert database.version == 7
        columns = {row[1] for row in database.query("PRAGMA table_info(telegram_updates)")}
        assert columns == {"update_id", "kind", "outcome", "reply_id", "received_at"}
        with database.transaction():
            database.execute(
                "INSERT INTO telegram_updates (update_id, kind, outcome, received_at) "
                "VALUES (7, 'ignored', 'ignored', ?)",
                (AT,),
            )
    finally:
        database.close()


def _first_six(tmp_path: Path) -> Path:
    directory = tmp_path / "phase6-migrations"
    directory.mkdir()
    for path in sorted(MIGRATIONS.glob("000[123456]_*.sql")):
        shutil.copy(path, directory / path.name)
    return directory


def test_0007_migrates_a_version_6_receipt(tmp_path: Path) -> None:
    state = tmp_path / "state"
    state.mkdir(mode=0o700)
    database = Database.open(state, migrations=_first_six(tmp_path))
    with database.transaction():
        database.execute(
            "INSERT INTO telegram_updates (update_id, user_id, chat_id, kind, received_at) "
            "VALUES (10, 123, 456, 'message', ?)",
            (AT,),
        )
    database.close()
    database = Database.open(state)
    try:
        rows = database.query("SELECT update_id, kind, outcome FROM telegram_updates")
        assert rows == [(10, "message", "handled")]
    finally:
        database.close()


def test_outbox_has_no_text_column(tmp_path: Path) -> None:
    database = _open(tmp_path)
    try:
        columns = {row[1] for row in database.query("PRAGMA table_info(telegram_outbox)")}
        assert "text" not in columns
        assert {"outbox_id", "chat_id", "template", "params", "created_at"} <= columns
        with database.transaction(), pytest.raises(ConflictError):
            database.execute(
                "INSERT INTO telegram_outbox (chat_id, template, params, created_at) "
                "VALUES (5, 'reply_help', 'not json', ?)",
                (AT,),
            )
    finally:
        database.close()


def test_state_row_is_single_and_starts_unpaused(tmp_path: Path) -> None:
    database = _open(tmp_path)
    try:
        assert database.query("SELECT next_offset, paused FROM telegram_state") == [(0, 0)]
        with database.transaction(), pytest.raises(ConflictError):
            database.execute("INSERT INTO telegram_state (singleton) VALUES (2)")
    finally:
        database.close()


def test_review_requests_gain_presented_locally_at(tmp_path: Path) -> None:
    database = _open(tmp_path)
    try:
        columns = {row[1] for row in database.query("PRAGMA table_info(review_requests)")}
        assert "presented_locally_at" in columns
    finally:
        database.close()
