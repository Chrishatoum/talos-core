"""The simulated Telegram transport (default; never contacts Telegram).

Updates are injected in process: by tests, or with ``talos serve --console`` from lines typed
on the terminal, which arrive as messages from the first allowed user. Replies go to
``output`` (the terminal) instead of Telegram.
"""

import asyncio
import contextlib
import itertools
from collections.abc import Callable

from talos.command.telegram import TelegramUpdate


class SimulatedTransport:
    def __init__(self, owner_id: int, output: Callable[[str], None] | None = None) -> None:
        self._owner = owner_id
        self._output = output
        self._queue: asyncio.Queue[TelegramUpdate] = asyncio.Queue()
        self._ids = itertools.count(1)
        self._next_id = 1
        self.sent: list[tuple[int, str, tuple[tuple[str, str], ...]]] = []
        self.answers: list[tuple[str, str | None]] = []

    def resume_after(self, offset: int) -> None:
        """Number new updates after the stored offset, as Telegram would."""
        self._ids = itertools.count(max(offset, 1))

    def type_message(
        self,
        text: str,
        *,
        user_id: int | None = None,
        chat_id: int | None = None,
        chat_type: str = "private",
    ) -> None:
        """A message from the owner, unless another sender is named (tests send strangers)."""
        self._queue.put_nowait(
            TelegramUpdate(
                update_id=next(self._ids),
                kind="message",
                user_id=self._owner if user_id is None else user_id,
                chat_id=self._owner if chat_id is None else chat_id,
                chat_type=chat_type,
                text=text,
            )
        )

    def press(self, data: str) -> None:
        update_id = next(self._ids)
        self._queue.put_nowait(
            TelegramUpdate(
                update_id=update_id,
                kind="callback",
                user_id=self._owner,
                chat_id=self._owner,
                chat_type="private",
                callback_id=f"sim-{update_id}",
                callback_data=data,
            )
        )

    async def get_updates(self, offset: int | None, timeout: int) -> list[TelegramUpdate]:
        batch: list[TelegramUpdate] = []
        with contextlib.suppress(TimeoutError):
            batch.append(await asyncio.wait_for(self._queue.get(), timeout))
        while not self._queue.empty():
            batch.append(self._queue.get_nowait())
        return [update for update in batch if offset is None or update.update_id >= offset]

    async def send(self, chat_id: int, text: str, buttons: tuple[tuple[str, str], ...]) -> None:
        self.sent.append((chat_id, text, buttons))
        if self._output is not None:
            labels = "".join(f"\n  [{label}] press {data}" for label, data in buttons)
            self._output(f"TALOS> {text}{labels}")

    async def answer_callback(self, callback_id: str, text: str | None) -> None:
        self.answers.append((callback_id, text))
