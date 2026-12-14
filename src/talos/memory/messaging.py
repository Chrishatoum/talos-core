"""Messaging state: the pause flag, Telegram update receipts, the outbox and notification
marks (D-064). Rows hold ids, closed values, counts and times only, never message text."""

from datetime import timedelta
from typing import Literal

from talos.memory.database import Database
from talos.memory.records import parse_time, timestamp
from talos.sentinel.authorizer import Clock

PausedBy = Literal["telegram", "local"]
UpdateKind = Literal["message", "callback", "ignored"]
Outcome = Literal["handled", "refused", "error", "ignored"]


QUIET_SPELL = timedelta(days=6)
"""Telegram renumbers after a week without updates; re-anchor a day earlier."""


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

    # -- update receipts and the polling offset -------------------------------------------

    def next_offset(self) -> int:
        """The offset to pass to Telegram: every update below it is confirmed."""
        return int(
            str(self._db.query("SELECT next_offset FROM telegram_state WHERE singleton = 1")[0][0])
        )

    def poll_offset(self) -> int | None:
        """The offset for the next poll, or ``None`` after a quiet spell. Telegram numbers the
        first update after at least a week without updates at random, possibly below the
        stored offset; polling without an offset then returns the earliest unconfirmed update.
        Telegram keeps unconfirmed updates for 24 hours, so nothing old comes back."""
        latest = self._db.query("SELECT max(received_at) FROM telegram_updates")[0][0]
        if latest is None or self._clock() - parse_time(str(latest)) >= QUIET_SPELL:
            return None
        return self.next_offset()

    def reanchor(self, first_update_id: int) -> None:
        """After a poll without an offset: continue from Telegram's new numbering."""
        self._db.execute(
            "UPDATE telegram_state SET next_offset = ? WHERE singleton = 1", (first_update_id,)
        )

    def seen(self, update_id: int) -> bool:
        """A receipt exists, or the id is below the offset. After a quiet spell the poller
        re-anchors the offset to Telegram's new numbering before processing anything."""
        return update_id < self.next_offset() or bool(
            self._db.query("SELECT 1 FROM telegram_updates WHERE update_id = ?", (update_id,))
        )

    def record(
        self, update_id: int, kind: UpdateKind, outcome: Outcome, reply_id: int | None
    ) -> None:
        self._db.execute(
            "INSERT INTO telegram_updates (update_id, kind, outcome, reply_id, received_at)"
            " VALUES (?, ?, ?, ?, ?)",
            (update_id, kind, outcome, reply_id, timestamp(self._clock)),
        )

    def advance(self, update_id: int) -> None:
        """Confirm every update up to ``update_id``. Never moves backwards."""
        self._db.execute(
            "UPDATE telegram_state SET next_offset = max(next_offset, ?) WHERE singleton = 1",
            (update_id + 1,),
        )

    # -- outbox ---------------------------------------------------------------------------

    def enqueue(self, chat_id: int, template: str, params: str) -> int:
        """Queue a structured reply; its text is rendered when it is delivered (D-064)."""
        self._db.execute(
            "INSERT INTO telegram_outbox (chat_id, template, params, created_at)"
            " VALUES (?, ?, ?, ?)",
            (chat_id, template, params, timestamp(self._clock)),
        )
        return int(str(self._db.query("SELECT last_insert_rowid()")[0][0]))

    def pending(self, limit: int = 20) -> list[tuple[int, int, str, str, int]]:
        """Undelivered rows in order: id, chat, template, parameters, attempts."""
        return [
            (int(str(a)), int(str(b)), str(c), str(d), int(str(e)))
            for a, b, c, d, e in self._db.query(
                "SELECT outbox_id, chat_id, template, params, attempts FROM telegram_outbox"
                " WHERE sent_at IS NULL AND failed_at IS NULL ORDER BY outbox_id LIMIT ?",
                (limit,),
            )
        ]

    def mark_sent(self, outbox_id: int) -> None:
        with self._db.transaction():
            self._db.execute(
                "UPDATE telegram_outbox SET sent_at = ?, attempts = attempts + 1"
                " WHERE outbox_id = ? AND sent_at IS NULL",
                (timestamp(self._clock), outbox_id),
            )

    def mark_attempt(self, outbox_id: int) -> None:
        with self._db.transaction():
            self._db.execute(
                "UPDATE telegram_outbox SET attempts = attempts + 1 WHERE outbox_id = ?",
                (outbox_id,),
            )

    def mark_failed(self, outbox_id: int) -> None:
        with self._db.transaction():
            self._db.execute(
                "UPDATE telegram_outbox SET failed_at = ?, attempts = attempts + 1"
                " WHERE outbox_id = ? AND sent_at IS NULL",
                (timestamp(self._clock), outbox_id),
            )
