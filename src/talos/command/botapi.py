"""The Telegram Bot API transport, over python-telegram-bot's ``Bot`` as an HTTP client only.

Disabled by default: it is built only for ``transport = "bot-api"`` together with
``talos serve --live-telegram`` (D-063). Long polling only, never a webhook; it refuses to
start while a webhook is set and never deletes one. Errors carry no message, and the HTTP
libraries' loggers are kept quiet because their request lines contain the token.
This is the only module that imports ``telegram``.
"""

import logging
import os
from datetime import timedelta

from telegram import Bot, InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram import error as tg
from telegram.request import BaseRequest

from talos.command.telegram import Rejected, RetryAfter, TelegramUpdate, Unavailable
from talos.errors import ConfigError

ALLOWED_UPDATES = ("message", "callback_query")
_QUIET = ("httpx", "httpcore", "telegram", "telegram.ext", "telegram.Bot")


def _quiet_http_logs() -> None:
    for name in _QUIET:
        logging.getLogger(name).setLevel(logging.WARNING)


def _translate(error: tg.TelegramError) -> Exception:
    if isinstance(error, tg.RetryAfter):
        after = error.retry_after
        seconds = after.total_seconds() if isinstance(after, timedelta) else float(after)
        return RetryAfter(seconds)
    if isinstance(error, tg.BadRequest | tg.Forbidden | tg.InvalidToken | tg.ChatMigrated):
        return Rejected()
    if isinstance(error, tg.Conflict):
        return Rejected()
    return Unavailable()


class BotApiTransport:
    def __init__(
        self,
        token: str,
        *,
        request: BaseRequest | None = None,
        get_updates_request: BaseRequest | None = None,
    ) -> None:
        _quiet_http_logs()
        # python-telegram-bot's documented opt-in: retry_after as a timedelta, no warning.
        os.environ.setdefault("PTB_TIMEDELTA", "1")
        self._bot = Bot(token, request=request, get_updates_request=get_updates_request)

    def __repr__(self) -> str:
        return "BotApiTransport(<token omitted>)"

    async def start(self) -> None:
        try:
            await self._bot.initialize()
            info = await self._bot.get_webhook_info()
        except tg.TelegramError:
            raise ConfigError("Telegram could not be reached or refused the token") from None
        if info.url:
            raise ConfigError(
                "a webhook is set for this bot; TALOS uses long polling only and will not"
                " remove it for you"
            )

    async def close(self) -> None:
        try:
            await self._bot.shutdown()
        except tg.TelegramError:
            return

    async def get_updates(self, offset: int | None, timeout: int) -> list[TelegramUpdate]:
        try:
            updates = await self._bot.get_updates(
                offset=offset,
                limit=100,
                timeout=timeout,
                allowed_updates=list(ALLOWED_UPDATES),
                read_timeout=timeout + 10,
            )
        except tg.TelegramError as error:
            raise _translate(error) from None
        return [_convert(update) for update in updates]

    async def send(self, chat_id: int, text: str, buttons: tuple[tuple[str, str], ...]) -> None:
        markup = None
        if buttons:
            rows = [
                [
                    InlineKeyboardButton(label, callback_data=data)
                    for label, data in buttons[i : i + 2]
                ]
                for i in range(0, len(buttons), 2)
            ]
            markup = InlineKeyboardMarkup(rows)
        try:
            await self._bot.send_message(chat_id, text, reply_markup=markup)
        except tg.TelegramError as error:
            raise _translate(error) from None

    async def answer_callback(self, callback_id: str, text: str | None) -> None:
        try:
            await self._bot.answer_callback_query(callback_id, text=text)
        except tg.TelegramError as error:
            raise _translate(error) from None


def _convert(update: Update) -> TelegramUpdate:
    message = update.message
    if message is not None:
        user = message.from_user
        return TelegramUpdate(
            update_id=update.update_id,
            kind="message",
            user_id=None if user is None else user.id,
            chat_id=message.chat.id,
            chat_type=message.chat.type,
            text=message.text,
        )
    query = update.callback_query
    if query is not None:
        chat = None if query.message is None else query.message.chat
        return TelegramUpdate(
            update_id=update.update_id,
            kind="callback",
            user_id=query.from_user.id,
            chat_id=None if chat is None else chat.id,
            chat_type=None if chat is None else chat.type,
            callback_id=query.id,
            callback_data=query.data,
        )
    return TelegramUpdate(update_id=update.update_id, kind="other")
