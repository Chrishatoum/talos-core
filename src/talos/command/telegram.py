"""Telegram interface with a durable update ledger and a transport-neutral boundary."""

from dataclasses import dataclass
from typing import Protocol

from talos.errors import ConflictError
from talos.memory.database import Database
from talos.memory.records import timestamp
from talos.sentinel.authorizer import Clock


@dataclass(frozen=True)
class TelegramUpdate:
    update_id: int
    user_id: int
    chat_id: int
    kind: str
    text: str | None = None
    callback_data: str | None = None


class TelegramTransport(Protocol):
    def send(self, chat_id: int, text: str) -> None: ...

    def answer_callback(self, callback_id: str) -> None: ...


class ApplicationServiceProtocol(Protocol):
    def submit_synthetic_goal(self, text: str) -> tuple[str, str]: ...

    def status(self) -> str: ...

    def tasks(self) -> str: ...

    def cancel(self, task_id: str) -> str: ...

    def approvals(self) -> str: ...

    def limits(self) -> str: ...

    def approve_draft(self, request_id: str, code: str) -> str: ...

    def approve_disclosure(self, request_id: str, code: str) -> tuple[str, ...]: ...


class FakeTelegramTransport:
    def __init__(self) -> None:
        self.messages: list[tuple[int, str]] = []
        self.answers: list[str] = []

    def send(self, chat_id: int, text: str) -> None:
        self.messages.append((chat_id, text))

    def answer_callback(self, callback_id: str) -> None:
        self.answers.append(callback_id)


class TelegramStore:
    def __init__(self, database: Database, clock: Clock) -> None:
        self._database = database
        self._clock = clock

    def record(self, update: TelegramUpdate) -> bool:
        if update.update_id < 0:
            raise ConflictError("Telegram update ids must be non-negative")
        with self._database.transaction():
            existed = self._database.query(
                "SELECT 1 FROM telegram_updates WHERE update_id = ?", (update.update_id,)
            )
            if existed:
                return False
            now = timestamp(self._clock)
            self._database.execute(
                "INSERT INTO telegram_updates "
                "(update_id, user_id, chat_id, kind, received_at) VALUES (?, ?, ?, ?, ?)",
                (update.update_id, update.user_id, update.chat_id, update.kind, now),
            )
            return True


def parse_command(text: str) -> tuple[str, tuple[str, ...]]:
    stripped = text.strip()
    if not stripped.startswith("/") or "\n" in stripped:
        raise ConflictError("Telegram commands must be one non-empty line")
    parts = stripped.split()
    command = parts[0].split("@", 1)[0].lower()
    return command, tuple(parts[1:])


class TelegramInterface:
    def __init__(
        self,
        database: Database,
        transport: TelegramTransport,
        clock: Clock,
        allowed_user_ids: frozenset[int],
        allowed_chat_ids: frozenset[int],
        service: ApplicationServiceProtocol | None = None,
    ) -> None:
        self._database = database
        self._transport = transport
        self._store = TelegramStore(database, clock)
        self._allowed_users = allowed_user_ids
        self._allowed_chats = allowed_chat_ids
        self._service = service

    def handle(self, update: TelegramUpdate) -> str:
        if update.user_id not in self._allowed_users:
            raise ConflictError("this Telegram user is not allowed")
        if update.chat_id not in self._allowed_chats:
            raise ConflictError("this Telegram chat is not allowed")
        if not self._store.record(update):
            return "duplicate"

        if update.kind == "callback":
            return self._handle_callback(update)
        if update.kind == "message" and update.text is not None:
            return self._handle_message(update)
        raise ConflictError("Telegram update is malformed")

    def _handle_message(self, update: TelegramUpdate) -> str:
        text = update.text
        if text is None:
            raise ConflictError("Telegram message has no text")
        try:
            command, arguments = parse_command(text)
        except ConflictError:
            self._transport.send(update.chat_id, "error: unsupported command")
            return "error"
        if command in ("/help", "/status", "/tasks", "/limits", "/approvals"):
            if arguments:
                self._transport.send(update.chat_id, "error: command takes no arguments")
                return "error"
            if command == "/help":
                response = "Commands: /status /tasks /limits /cancel /approvals /help"
            elif self._service is None:
                response = {
                    "/status": "TALOS status: no live work interface in the synthetic PoC",
                    "/tasks": "Tasks: synthetic status only",
                    "/limits": "Limits: unknown",
                    "/approvals": "Approvals: use the local private interface",
                }[command]
            elif command == "/status":
                response = self._service.status()
            elif command == "/tasks":
                response = self._service.tasks()
            elif command == "/limits":
                response = self._service.limits()
            else:
                response = self._service.approvals()
            self._transport.send(update.chat_id, response)
            return "handled"
        if command == "/cancel":
            if len(arguments) != 1:
                self._transport.send(update.chat_id, "error: cancel requires a task id")
                return "error"
            if self._service is None:
                self._transport.send(update.chat_id, "cancel: use the local owner interface")
                return "handled"
            try:
                response = self._service.cancel(arguments[0])
            except (ConflictError, ValueError):
                response = "error: the task could not be cancelled"
            self._transport.send(update.chat_id, response)
            return "handled"
        if command == "/task":
            if self._service is None:
                self._transport.send(
                    update.chat_id, "task: synthetic task submission is not enabled"
                )
                return "handled"
            if not arguments:
                self._transport.send(update.chat_id, "error: task requires synthetic text")
                return "error"
            try:
                goal_id, task_id = self._service.submit_synthetic_goal(" ".join(arguments))
            except (ValueError, ConflictError):
                self._transport.send(update.chat_id, "error: synthetic task was rejected")
                return "error"
            self._transport.send(
                update.chat_id,
                f"task submitted: goal {goal_id} task {task_id}",
            )
            return "handled"
        self._transport.send(update.chat_id, "error: unsupported command")
        return "error"

    def _handle_callback(self, update: TelegramUpdate) -> str:
        self._transport.answer_callback(str(update.update_id))
        data = update.callback_data or ""
        parts = data.split(":")
        if len(parts) != 3:
            self._transport.send(update.chat_id, "error: malformed callback")
            return "error"
        kind, request_id, code = parts
        if self._service is None:
            self._transport.send(update.chat_id, "error: callbacks require the application service")
            return "error"
        try:
            if kind == "draft":
                response = self._service.approve_draft(request_id, code)
            elif kind == "disclosure":
                self._service.approve_disclosure(request_id, code)
                response = "disclosure approved"
            else:
                raise ConflictError("unknown callback")
        except (ConflictError, ValueError):
            response = "error: callback is stale, replayed or invalid"
        self._transport.send(update.chat_id, response)
        return "handled"
