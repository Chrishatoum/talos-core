"""A fake Telegram transport. It never leaves the process."""

from collections import deque
from collections.abc import Iterable

from talos.command.telegram import TelegramUpdate, TransportError


class FakeTransport:
    def __init__(self) -> None:
        self.inbox: deque[TelegramUpdate] = deque()
        self.sent: list[tuple[int, str, tuple[tuple[str, str], ...]]] = []
        self.answers: list[tuple[str, str | None]] = []
        self.offsets: list[int | None] = []
        self.send_errors: deque[TransportError] = deque()
        self.poll_errors: deque[TransportError] = deque()

    def queue(self, updates: Iterable[TelegramUpdate]) -> None:
        self.inbox.extend(updates)

    async def get_updates(self, offset: int | None, timeout: int) -> list[TelegramUpdate]:
        self.offsets.append(offset)
        if self.poll_errors:
            raise self.poll_errors.popleft()
        batch = [u for u in self.inbox if offset is None or u.update_id >= offset]
        self.inbox.clear()
        return batch

    async def send(self, chat_id: int, text: str, buttons: tuple[tuple[str, str], ...]) -> None:
        if self.send_errors:
            raise self.send_errors.popleft()
        self.sent.append((chat_id, text, buttons))

    async def answer_callback(self, callback_id: str, text: str | None) -> None:
        self.answers.append((callback_id, text))
