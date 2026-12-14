"""Delivers queued replies in order, rendering each one only now (D-064).

At most one message per second to a chat; ``RetryAfter`` is honoured; network trouble backs
off from 1 to 60 seconds; a permanent refusal is recorded and the next row goes. Delivery is
at least once: a crash between sending and recording repeats that one message.
"""

import asyncio
import contextlib
from collections.abc import Awaitable, Callable

from talos.command.messages import render
from talos.command.telegram import Rejected, RetryAfter, TelegramTransport, Unavailable
from talos.memory.messaging import MessagingStore

PER_CHAT_INTERVAL = 1.0
MAX_BACKOFF = 60.0
IDLE_WAIT = 1.0


class OutboxSender:
    def __init__(
        self,
        messaging: MessagingStore,
        transport: TelegramTransport,
        *,
        clock: Callable[[], float],
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._messaging = messaging
        self._transport = transport
        self._clock = clock
        self._sleep = sleep
        self._last: dict[int, float] = {}
        self._backoff = 0.0
        self.wakeup = asyncio.Event()

    async def run(self, stopping: asyncio.Event) -> None:
        while not stopping.is_set():
            if not await self.send_one():
                self.wakeup.clear()
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(self.wakeup.wait(), IDLE_WAIT)

    async def drain(self) -> None:
        """Send until nothing deliverable is left (used at shutdown and by tests)."""
        while self._messaging.pending(1):
            await self.send_one()

    async def send_one(self) -> bool:
        """Try the oldest queued row once. Returns whether a row was there."""
        rows = self._messaging.pending(1)
        if not rows:
            return False
        outbox_id, chat_id, template, params, _ = rows[0]
        try:
            rendered = render(template, params)
        except (KeyError, ValueError, TypeError):
            self._messaging.mark_failed(outbox_id)
            return True
        wait = self._last.get(chat_id, -PER_CHAT_INTERVAL) + PER_CHAT_INTERVAL - self._clock()
        if wait > 0:
            await self._sleep(wait)
        try:
            await self._transport.send(chat_id, rendered.text, rendered.buttons)
        except RetryAfter as error:
            self._messaging.mark_attempt(outbox_id)
            await self._sleep(max(1.0, float(error.seconds)))
            return True
        except Unavailable:
            self._messaging.mark_attempt(outbox_id)
            self._backoff = min(MAX_BACKOFF, max(1.0, self._backoff * 2))
            await self._sleep(self._backoff)
            return True
        except Rejected:
            self._messaging.mark_failed(outbox_id)
            return True
        self._backoff = 0.0
        self._last[chat_id] = self._clock()
        self._messaging.mark_sent(outbox_id)
        return True
