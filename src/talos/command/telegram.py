"""Telegram interface: owner-only, atomic per update, structured replies (D-059, D-064, D-065).

Each update from the owner's private chat is processed in one outermost transaction: the
receipt, the effect, the queued reply and the polling offset commit together, so a crash
either repeats the whole update or none of it, and a redelivered update is a duplicate. An
expected refusal rolls the effect back and commits the receipt with a refusal reply instead.
Updates from anyone else are confirmed silently, recording only their update id.
"""

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

from talos.command.messages import LIST_LIMIT, Template, encode, reason_of
from talos.errors import ConflictError, StateError, TalosError
from talos.memory.database import Database
from talos.memory.messaging import MessagingStore, Outcome, UpdateKind
from talos.service import ApplicationService, ApprovalEntry, TaskList

MAX_INCOMING_CHARS = 4096
_CALLBACK = ("a", "r")


@dataclass(frozen=True)
class TelegramUpdate:
    update_id: int
    kind: Literal["message", "callback", "other"]
    user_id: int | None = None
    chat_id: int | None = None
    chat_type: str | None = None
    text: str | None = field(default=None, repr=False)
    callback_id: str | None = None
    callback_data: str | None = field(default=None, repr=False)


@dataclass(frozen=True)
class Processed:
    outcome: Literal["handled", "refused", "error", "ignored", "duplicate"]
    answer: str | None = None
    """For a callback from the owner: the short answer shown on the button press."""


class TransportError(Exception):
    """A transport failure. Carries no message: Telegram's text is never logged."""


class RetryAfter(TransportError):
    def __init__(self, seconds: float) -> None:
        super().__init__()
        self.seconds = seconds


class Unavailable(TransportError):
    """Network trouble or a server error: try again later."""


class Rejected(TransportError):
    """Telegram refused this request permanently (for example a bad request)."""


class TelegramTransport(Protocol):
    async def get_updates(self, offset: int | None, timeout: int) -> list[TelegramUpdate]:
        """``offset=None`` asks for the earliest unconfirmed update (Bot API default)."""
        ...

    async def send(self, chat_id: int, text: str, buttons: tuple[tuple[str, str], ...]) -> None: ...

    async def answer_callback(self, callback_id: str, text: str | None) -> None: ...


@dataclass(frozen=True)
class _Reply:
    template: Template
    params: dict[str, Any] = field(default_factory=dict)
    outcome: Outcome = "handled"
    answer: str | None = None


class _Refused(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__()
        self.reason = reason


class TelegramInterface:
    def __init__(
        self,
        database: Database,
        service: ApplicationService,
        messaging: MessagingStore,
        *,
        allowed_users: frozenset[int],
        allowed_chats: frozenset[int],
    ) -> None:
        self._db = database
        self._service = service
        self._messaging = messaging
        self._users = allowed_users
        self._chats = allowed_chats
        self._commands: dict[str, Callable[[str], _Reply]] = {
            "/start": lambda _: _Reply(Template.START),
            "/help": lambda _: _Reply(Template.HELP),
            "/task": self._task,
            "/status": self._status,
            "/tasks": lambda _: _Reply(Template.TASKS, _list(self._service.tasks(LIST_LIMIT))),
            "/history": lambda _: _Reply(
                Template.HISTORY, _list(self._service.history(LIST_LIMIT))
            ),
            "/workers": self._workers,
            "/limits": self._limits,
            "/approvals": self._approvals,
            "/cancel": self._cancel,
            "/pause": self._pause,
            "/resume": self._resume,
        }

    # -- processing -----------------------------------------------------------------------

    def authorized(self, update: TelegramUpdate) -> bool:
        return (
            update.kind in ("message", "callback")
            and update.chat_type == "private"
            and update.user_id in self._users
            and update.chat_id in self._chats
            and update.chat_id == update.user_id
        )

    def process(self, update: TelegramUpdate) -> Processed:
        if self._messaging.seen(update.update_id):
            return Processed("duplicate")
        if not self.authorized(update):
            with self._db.transaction(outermost=True):
                self._messaging.record(update.update_id, "ignored", "ignored", None)
                self._messaging.advance(update.update_id)
            return Processed("ignored")
        kind: UpdateKind = "callback" if update.kind == "callback" else "message"
        chat = int(update.chat_id or 0)
        try:
            with self._db.transaction(outermost=True):
                reply = self._effect(update)
                self._commit(update, kind, chat, reply)
        except _Refused as refused:
            self._service.discard_after_commit()
            reply = _Reply(
                Template.REFUSED, {"reason": refused.reason}, "refused", _short(refused.reason)
            )
        except StateError:
            self._service.discard_after_commit()
            raise
        except Exception:
            # A bug must not wedge polling: the update is confirmed with a fixed reply.
            self._service.discard_after_commit()
            reply = _Reply(Template.ERROR, {}, "error", "Something went wrong.")
        else:
            self._service.run_after_commit()
            return Processed(reply.outcome, reply.answer if kind == "callback" else None)
        with self._db.transaction(outermost=True):
            self._commit(update, kind, chat, reply)
        return Processed(reply.outcome, reply.answer if kind == "callback" else None)

    def _commit(self, update: TelegramUpdate, kind: UpdateKind, chat: int, reply: _Reply) -> None:
        outbox_id = self._messaging.enqueue(
            chat, reply.template.value, encode(reply.template, reply.params)
        )
        self._messaging.record(update.update_id, kind, reply.outcome, outbox_id)
        self._messaging.advance(update.update_id)

    def _effect(self, update: TelegramUpdate) -> _Reply:
        try:
            if update.kind == "callback":
                return self._callback(update.callback_data or "")
            return self._message(update.text or "")
        except TalosError as error:
            if isinstance(error, StateError) and not _expected(error):
                raise
            raise _Refused(reason_of(error)) from None

    # -- messages -------------------------------------------------------------------------

    def _message(self, text: str) -> _Reply:
        if len(text) > MAX_INCOMING_CHARS:
            raise _Refused("too_long")
        stripped = text.strip()
        if not stripped.startswith("/"):
            return _Reply(Template.UNKNOWN)
        head, _, rest = stripped.partition(" ")
        command = head.split("@", 1)[0].lower()
        handler = self._commands.get(command)
        if handler is None:
            return _Reply(Template.UNKNOWN)
        return handler(rest.strip())

    def _task(self, text: str) -> _Reply:
        submitted = self._service.submit(text)
        return _Reply(
            Template.SUBMITTED,
            {
                "goal_id": submitted.goal_id,
                "task_id": submitted.task_id,
                "classification": submitted.classification,
                "level": submitted.level,
            },
        )

    def _status(self, _: str) -> _Reply:
        overview = self._service.overview()
        return _Reply(Template.STATUS, overview.model_dump())

    def _workers(self, _: str) -> _Reply:
        entries = [entry.model_dump() for entry in self._service.workers()]
        for entry in entries:
            entry["task_ids"] = list(entry["task_ids"])
        return _Reply(Template.WORKERS, {"entries": entries})

    def _limits(self, _: str) -> _Reply:
        entries = []
        for entry in self._service.limits():
            report = entry.report
            entries.append(
                {
                    "destination_id": entry.destination_id,
                    "session": None if report is None else report.remaining.session,
                    "weekly": None if report is None else report.remaining.weekly,
                    "session_reset": None if report is None else report.session_reset.isoformat(),
                    "weekly_reset": None if report is None else report.weekly_reset.isoformat(),
                    "age_minutes": None
                    if entry.age is None
                    else int(entry.age.total_seconds() // 60),
                }
            )
        return _Reply(Template.LIMITS, {"entries": entries})

    def _approvals(self, _: str) -> _Reply:
        entries = self._service.approvals()
        shown = [_approval(entry, self._code(entry)) for entry in entries[:LIST_LIMIT]]
        return _Reply(
            Template.APPROVALS,
            {"entries": shown, "more": max(0, len(entries) - LIST_LIMIT)},
        )

    def _code(self, entry: ApprovalEntry) -> str | None:
        if not entry.remote or entry.request_id is None:
            return None
        rows = self._db.query(
            "SELECT digest FROM review_requests WHERE request_id = ?", (entry.request_id,)
        )
        return str(rows[0][0])[:12] if rows else None

    def _cancel(self, argument: str) -> _Reply:
        if not argument or " " in argument:
            raise _Refused("usage_cancel")
        result = self._service.cancel(argument)
        return _Reply(
            Template.CANCELLED, {"task_id": result.task_id, "cancelled": result.cancelled}
        )

    def _pause(self, _: str) -> _Reply:
        self._service.pause("telegram")
        return _Reply(Template.PAUSED)

    def _resume(self, _: str) -> _Reply:
        self._service.resume()
        return _Reply(Template.RESUMED)

    # -- callbacks ------------------------------------------------------------------------

    def _callback(self, data: str) -> _Reply:
        if data in {
            f"menu:{name}"
            for name in ("start", "tasks", "status", "history", "approvals", "workers", "limits")
        }:
            return self._commands["/" + data[5:]]("")
        parts = data.split(":")
        if len(parts) != 3 or parts[0] not in _CALLBACK:
            if parts and parts[0] in ("d", "disclosure"):
                raise _Refused("disclosure_local")
            raise _Refused("malformed")
        action, request_id, code = parts
        if action == "a":
            status = self._service.approve_presented(request_id, code)
            task_id = self._task_of(request_id)
            params = {"task_id": task_id, "approved": True, "status": status}
            return _Reply(Template.DECIDED, params, answer="Approved")
        self._service.reject_presented(request_id, code)
        params = {"task_id": self._task_of(request_id), "approved": False, "status": "Rejected"}
        return _Reply(Template.DECIDED, params, answer="Rejected")

    def _task_of(self, request_id: str) -> str:
        return str(
            self._db.query(
                "SELECT task_id FROM review_requests WHERE request_id = ?", (request_id,)
            )[0][0]
        )


def _expected(error: StateError) -> bool:
    """A conflict is an expected refusal; any other state error is a fault."""
    return isinstance(error, ConflictError)


def _list(tasks: TaskList) -> dict[str, Any]:
    return {
        "entries": [{"task_id": e.task_id, "status": e.status} for e in tasks.entries],
        "more": tasks.more,
    }


def _approval(entry: ApprovalEntry, code: str | None) -> dict[str, Any]:
    return {
        "task_id": entry.task_id,
        "kind": entry.kind,
        "status": entry.status,
        "remote": entry.remote and code is not None,
        "request_id": entry.request_id if code else None,
        "code": code,
        "expires_at": None if entry.expires_at is None else entry.expires_at.isoformat(),
    }


def _short(reason: str) -> str:
    return {
        "not_presented": "Show it locally first.",
        "needs_local": "Decide this one locally.",
        "disclosure_local": "Disclosures are approved locally.",
        "expired": "Expired.",
        "closed": "No longer open.",
    }.get(reason, "Refused.")
