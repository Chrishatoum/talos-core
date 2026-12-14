"""Typed configuration loaded from a private TOML file in the config root.

Configuration declares where data lives and which domains and categories exist. It
cannot define destinations, grants or policy.
"""

import os
import stat
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BeforeValidator, Field, StringConstraints, ValidationError, field_validator

from talos.errors import ConfigError
from talos.models import Name, StrictModel
from talos.sentinel.roots import StorageRoots, validate_roots

MAX_CONFIG_BYTES = 64 * 1024


def _to_path(value: object) -> object:
    if not isinstance(value, str) or not value:
        return value
    try:
        return Path(value).expanduser()
    except RuntimeError:
        raise ValueError("home directory could not be determined") from None


def _to_names(value: object) -> object:
    if not isinstance(value, list):
        return value
    # Check before building the set: nested arrays and tables are unhashable.
    if not all(isinstance(entry, str) for entry in value):
        raise ValueError("every entry must be a name")
    return frozenset(value)


def _to_int_tuple(value: object) -> object:
    if not isinstance(value, list | tuple):
        return value
    if not all(
        isinstance(entry, int) and not isinstance(entry, bool) and entry != 0 for entry in value
    ):
        raise ValueError("every Telegram id must be a non-zero integer")
    return tuple(value)


ConfigPath = Annotated[Path, BeforeValidator(_to_path)]
NameSet = Annotated[frozenset[Name], BeforeValidator(_to_names)]
TelegramIdSet = Annotated[tuple[int, ...], BeforeValidator(_to_int_tuple)]


class StorageConfig(StrictModel):
    code: ConfigPath
    vault: ConfigPath
    state: ConfigPath
    config: ConfigPath


CriterionText = Annotated[str, StringConstraints(min_length=1, max_length=200)]


class SubmissionConfig(StrictModel):
    """The label and acceptance criteria every Telegram submission receives (D-061)."""

    classification: Literal["internal", "confidential"]
    domain: Name
    category: Name
    criteria: Annotated[tuple[CriterionText, ...], Field(min_length=1, max_length=8)]
    review_level: Literal["none", "checks", "independent", "independent_and_owner"] = (
        "independent_and_owner"
    )

    @field_validator("criteria", mode="before")
    @classmethod
    def _criteria_tuple(cls, value: object) -> object:
        return tuple(value) if isinstance(value, list) else value


class TelegramConfig(StrictModel):
    transport: Literal["simulated", "bot-api"] = "simulated"
    allowed_user_ids: TelegramIdSet = ()
    allowed_chat_ids: TelegramIdSet = ()
    token_file: ConfigPath | None = None
    submission: SubmissionConfig | None = None


class RuntimeConfig(StrictModel):
    """Phase 7 runs simulated workers only (D-060). Real providers need the isolation gate."""

    mode: Literal["simulated"] = "simulated"


class Config(StrictModel):
    schema_version: Literal[1]
    domains: NameSet = Field(description="Registered domains. Unlisted domains are denied.")
    categories: NameSet = Field(description="Registered categories. Unlisted ones are denied.")
    storage: StorageConfig
    owner_id: Name | None = Field(
        default=None,
        description="The owner who decides drafts and disclosures. Gate commands need it.",
    )
    telegram: TelegramConfig | None = None
    runtime: RuntimeConfig = RuntimeConfig()


@dataclass(frozen=True)
class Installation:
    config: Config
    roots: StorageRoots


def load_installation(path: Path, *, package_dir: Path) -> Installation:
    """Load the config file, validate the storage roots and the file's own location."""
    try:
        absolute = path.expanduser().absolute()
    except RuntimeError:
        raise ConfigError("home directory in the config path could not be determined") from None
    config = _parse(_read_private_file(absolute))
    storage = config.storage
    roots = validate_roots(
        code=storage.code,
        vault=storage.vault,
        state=storage.state,
        config=storage.config,
        package_dir=package_dir,
    )
    real = Path(os.path.realpath(absolute))
    if not any(parent.samefile(roots.config) for parent in real.parents):
        raise ConfigError("configuration file must be stored inside the config root")
    _check_telegram(config, roots)
    return Installation(config=config, roots=roots)


def _check_telegram(config: Config, roots: StorageRoots) -> None:
    telegram = config.telegram
    if telegram is None:
        return
    if any(
        chat <= 0 or chat not in telegram.allowed_user_ids for chat in telegram.allowed_chat_ids
    ):
        # Notifications go to the first allowed chat: only an allowed user's private chat
        # (whose id equals the user id) may receive them, never a group.
        raise ConfigError("telegram.allowed_chat_ids must be private chats of allowed users")
    if telegram.token_file is not None:
        try:
            parent = Path(os.path.realpath(telegram.token_file.parent))
            inside = parent == roots.config or roots.config in parent.parents
        except OSError:
            inside = False
        if not inside:
            raise ConfigError("telegram.token_file must be inside the config root")
    elif telegram.transport == "bot-api":
        raise ConfigError("telegram.token_file is required for the bot-api transport")
    submission = telegram.submission
    if submission is not None and (
        submission.domain not in config.domains or submission.category not in config.categories
    ):
        raise ConfigError("telegram.submission: domain and category must be registered")


def _read_private_file(path: Path) -> str:
    if path.is_symlink():
        raise ConfigError("configuration file must not be a symlink")
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        raise ConfigError("configuration file not found") from None
    except OSError:
        raise ConfigError("configuration file could not be opened") from None
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode):
            raise ConfigError("configuration path must be a regular file")
        if info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ConfigError("configuration file permissions must be owner-only (0600)")
        with os.fdopen(descriptor, "rb", closefd=False) as handle:
            data = handle.read(MAX_CONFIG_BYTES + 1)
    finally:
        os.close(descriptor)
    if len(data) > MAX_CONFIG_BYTES:
        raise ConfigError("configuration file is too large")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        raise ConfigError("configuration file must be UTF-8") from None


def _parse(text: str) -> Config:
    try:
        document = tomllib.loads(text)
    except tomllib.TOMLDecodeError as error:
        # The parser message can quote file content, so report only the position.
        line = getattr(error, "lineno", None)
        where = f" near line {line}" if line else _position(str(error))
        raise ConfigError(f"invalid TOML{where}") from None
    try:
        return Config.model_validate(document)
    except ValidationError as error:
        problems = "\n".join(
            f"  {_describe(item['type'], item['loc'], item['msg'])}"
            for item in error.errors(include_input=False, include_url=False)
        )
        raise ConfigError(f"invalid configuration:\n{problems}") from None


def _describe(kind: str, location: tuple[int | str, ...], message: str) -> str:
    # An unknown key is file content, so name only the table that holds it. Every other
    # location is built from field names in the schema and list positions.
    if kind == "extra_forbidden":
        location, message = location[:-1], "unknown key (name not shown)"
    where = ".".join(str(part) for part in location) or "top level"
    return f"{where}: {message}"


def _position(message: str) -> str:
    _, found, tail = message.rpartition("(at line ")
    number = tail.split(",")[0]
    return f" near line {number}" if found and number.isdigit() else " (unknown line)"
