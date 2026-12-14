"""A Telegram interface over the synthetic memory world. No network, no token."""

import itertools
from dataclasses import dataclass, field

from talos.command.messages import render
from talos.command.telegram import TelegramInterface, TelegramUpdate
from talos.memory.messaging import MessagingStore
from talos.memory.recovery import Memory
from talos.service import ApplicationService
from tests.builders import REGISTRY
from tests.memory_world import MemoryWorld
from tests.unit.test_application_service import SUBMISSION, Control
from tests.unit.test_gate_service import OWNER

OWNER_CHAT = 111
STRANGER = 7351902468  # ten digits: cannot turn up by chance in stored values


@dataclass
class TelegramWorld:
    memory: MemoryWorld
    service: ApplicationService
    interface: TelegramInterface
    messaging: MessagingStore
    control: Control
    ids: "itertools.count[int]" = field(default_factory=lambda: itertools.count(1))

    def message(
        self,
        text: str,
        *,
        user: int = OWNER_CHAT,
        chat: int = OWNER_CHAT,
        chat_type: str = "private",
        update_id: int | None = None,
    ) -> TelegramUpdate:
        return TelegramUpdate(
            update_id=next(self.ids) if update_id is None else update_id,
            kind="message",
            user_id=user,
            chat_id=chat,
            chat_type=chat_type,
            text=text,
        )

    def press(
        self, data: str, *, user: int = OWNER_CHAT, update_id: int | None = None
    ) -> TelegramUpdate:
        return TelegramUpdate(
            update_id=next(self.ids) if update_id is None else update_id,
            kind="callback",
            user_id=user,
            chat_id=OWNER_CHAT,
            chat_type="private",
            callback_id=f"cb{update_id}",
            callback_data=data,
        )

    def send(self, update: TelegramUpdate) -> str | None:
        return self.interface.process(update).answer

    def replies(self) -> list[str]:
        """Every queued reply, rendered as the sender would deliver it."""
        rows = self.memory.database.query(
            "SELECT template, params FROM telegram_outbox ORDER BY outbox_id"
        )
        return [render(str(template), str(params)).text for template, params in rows]

    def last(self) -> str:
        return self.replies()[-1]


def telegram_world(memory: MemoryWorld) -> TelegramWorld:
    control = Control()
    service = ApplicationService(
        Memory(memory.database, memory.content, memory.records, memory.grants, memory.journal),
        memory.clock,
        OWNER,
        REGISTRY,
        submission=SUBMISSION,
        control=control,
    )
    messaging = MessagingStore(memory.database, memory.clock)
    interface = TelegramInterface(
        memory.database,
        service,
        messaging,
        allowed_users=frozenset({OWNER_CHAT}),
        allowed_chats=frozenset({OWNER_CHAT}),
    )
    return TelegramWorld(memory, service, interface, messaging, control)
