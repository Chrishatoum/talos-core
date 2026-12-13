"""Messaging state: the pause flag, Telegram update receipts, the outbox and notification
marks (D-064). Rows hold ids, closed values, counts and times only, never message text."""

from typing import Literal

from talos.memory.database import Database
from talos.memory.records import timestamp
from talos.sentinel.authorizer import Clock

PausedBy = Literal["telegram", "local"]


class MessagingStore:
    def __init__(self, database: Database, clock: Clock) -> None:
        self._db = database
        self._clock = clock

    # -- dispatch pause -------------------------------------------------------------------

    def paused(self) -> bool:
        rows = self._db.query("SELECT paused FROM telegram_state WHERE singleton = 1")
        return bool(rows and rows[0][0])

    def set_paused(self, by: PausedBy | None) -> bool:
        """Pause (``by`` names who) or resume (``None``). Returns the new state."""
        with self._db.transaction():
            if by is None:
                self._db.execute(
                    "UPDATE telegram_state SET paused = 0, paused_at = NULL, paused_by = NULL"
                    " WHERE singleton = 1"
                )
            else:
                self._db.execute(
                    "UPDATE telegram_state SET paused = 1, paused_at = ?, paused_by = ?"
                    " WHERE singleton = 1 AND paused = 0",
                    (timestamp(self._clock), by),
                )
        return self.paused()
