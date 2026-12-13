"""Migration 0006 adds only durable Telegram update deduplication."""

from pathlib import Path

from talos.memory.database import Database


def test_migration_0006_records_updates_once(tmp_path: Path) -> None:
    state = tmp_path / "state"
    state.mkdir(mode=0o700)
    database = Database.open(state)
    try:
        assert database.version == 6
        with database.transaction():
            database.execute(
                "INSERT INTO telegram_updates "
                "(update_id, user_id, chat_id, kind, received_at) "
                "VALUES (?, ?, ?, 'message', ?)",
                (10, 123, 456, "2026-12-13T20:30:00+01:00"),
            )
        assert database.query("SELECT update_id, user_id, chat_id, kind FROM telegram_updates") == [
            (10, 123, 456, "message")
        ]
    finally:
        database.close()
