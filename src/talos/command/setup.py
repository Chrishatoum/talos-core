"""Private Telegram credential setup (R2, D-063).

The bot token is read only from a hidden prompt, checked for its shape locally (Telegram is
never contacted) and written to a 0600 file in the private config root, outside the repository
and the state root. The token never appears in arguments, environment, logs, errors, the
configuration file or health output.
"""

import contextlib
import getpass
import os
import re
import stat
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from talos.errors import ConfigError

TOKEN_FILE = "telegram-token"  # noqa: S105 - a file name, not a secret
_TOKEN = re.compile(r"^[0-9]{5,12}:[A-Za-z0-9_-]{35,64}$")
_MAX_FILE = 256


@dataclass(frozen=True)
class SetupResult:
    token_file: Path
    user_id: int
    chat_id: int
    config_block: str


def _private_directory(path: Path) -> None:
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ConfigError("the config root must be a private directory owned by you (0700)")


def _positive(text: str, what: str) -> int:
    value = text.strip()
    if not value.isdigit() or int(value) <= 0:
        raise ConfigError(f"the {what} must be a positive whole number")
    return int(value)


def setup_telegram(
    config_root: Path,
    *,
    read_secret: Callable[[str], str] | None = None,
    read_line: Callable[[str], str] | None = None,
    replace: bool = False,
) -> SetupResult:
    read_secret = read_secret or getpass.getpass
    read_line = read_line or input
    _private_directory(config_root)
    target = config_root / TOKEN_FILE
    if target.exists() and not replace:
        raise ConfigError("the token file exists; use --replace to overwrite it")
    token = read_secret("Bot token from BotFather (input hidden): ").strip()
    if not _TOKEN.fullmatch(token):
        raise ConfigError("that does not look like a bot token; nothing was written")
    user_id = _positive(read_line("Your numeric Telegram user id: "), "user id")
    chat = read_line("Private chat id (Enter for the same as your user id): ").strip()
    chat_id = user_id if not chat else _positive(chat, "chat id")
    _write_private(target, (token + "\n").encode())
    block = "\n".join(
        [
            "[telegram]",
            'transport = "simulated"  # "bot-api" plus serve --live-telegram, once authorized',
            f"allowed_user_ids = [{user_id}]",
            f"allowed_chat_ids = [{chat_id}]",
            f'token_file = "{target}"',
        ]
    )
    return SetupResult(target, user_id, chat_id, block)


def _write_private(target: Path, data: bytes) -> None:
    descriptor, temporary = tempfile.mkstemp(dir=target.parent, prefix=".token-")
    try:
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        Path(temporary).replace(target)
    except BaseException:
        with contextlib.suppress(OSError):
            Path(temporary).unlink()
        raise


def read_token(path: Path) -> str:
    """The token from a regular 0600 file owned by this user in a private directory."""
    try:
        _private_directory(path.parent)
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except (OSError, ConfigError):
        raise ConfigError("the token file could not be opened privately") from None
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ConfigError("the token file must be a regular file owned by you with mode 0600")
        data = os.read(descriptor, _MAX_FILE + 1)
    finally:
        os.close(descriptor)
    try:
        token = data.decode("ascii").strip()
    except UnicodeDecodeError:
        token = ""
    if len(data) > _MAX_FILE or not _TOKEN.fullmatch(token):
        raise ConfigError("the token file does not hold a bot token")
    return token
