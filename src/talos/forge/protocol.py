"""Messages between the executor and the supervisor: one JSON object per line.

Standard library only. Decoding is strict and its errors never quote the input.
"""

import json
from collections.abc import Callable
from dataclasses import asdict, dataclass, fields
from enum import StrEnum
from typing import Any

from talos.errors import ProtocolError

MAX_LINE_BYTES = 64 * 1024


class Ending(StrEnum):
    EXITED = "exited"
    SIGNALED = "signaled"
    STOPPED = "stopped"
    NOT_STARTED = "not_started"
    START_FAILED = "start_failed"


@dataclass(frozen=True)
class Start:
    executable: str
    arguments: tuple[str, ...]
    environment: tuple[tuple[str, str], ...]
    cwd: str
    cpu_seconds: int
    file_size_bytes: int
    open_files: int
    term_grace_seconds: float
    confirm_timeout_seconds: float


@dataclass(frozen=True)
class Go:
    pass


@dataclass(frozen=True)
class Prepared:
    pgid: int


@dataclass(frozen=True)
class Final:
    ending: Ending
    exit_code: int | None
    signal: int | None
    group_gone: bool


Message = Start | Go | Prepared | Final

_TYPES: dict[str, type[Message]] = {
    "start": Start,
    "go": Go,
    "prepared": Prepared,
    "final": Final,
}


def _require(valid: bool) -> None:
    if not valid:
        raise ValueError


def _text(value: Any) -> str:
    _require(type(value) is str)
    return str(value)


def _integer(value: Any) -> int:
    _require(type(value) is int)  # a boolean is not an integer here
    return int(value)


def _optional_integer(value: Any) -> int | None:
    return None if value is None else _integer(value)


def _boolean(value: Any) -> bool:
    _require(type(value) is bool)
    return bool(value)


def _seconds(value: Any) -> float:
    _require(type(value) in (int, float))
    return float(value)


def _texts(value: Any) -> tuple[str, ...]:
    _require(type(value) is list)
    return tuple(_text(item) for item in value)


def _pairs(value: Any) -> tuple[tuple[str, str], ...]:
    _require(type(value) is list)
    pairs = []
    for item in value:
        name, text = _texts(item)
        pairs.append((name, text))
    return tuple(pairs)


def _group(value: Any) -> int:
    pgid = _integer(value)
    _require(pgid > 1)
    return pgid


_FIELDS: dict[type[Message], dict[str, Callable[[Any], Any]]] = {
    Start: {
        "executable": _text,
        "arguments": _texts,
        "environment": _pairs,
        "cwd": _text,
        "cpu_seconds": _integer,
        "file_size_bytes": _integer,
        "open_files": _integer,
        "term_grace_seconds": _seconds,
        "confirm_timeout_seconds": _seconds,
    },
    Go: {},
    Prepared: {"pgid": _group},
    Final: {
        "ending": lambda value: Ending(_text(value)),
        "exit_code": _optional_integer,
        "signal": _optional_integer,
        "group_gone": _boolean,
    },
}


def encode(message: Message) -> bytes:
    kind = next(name for name, cls in _TYPES.items() if type(message) is cls)
    line = json.dumps({"type": kind, **asdict(message)}).encode("ascii") + b"\n"
    if len(line) > MAX_LINE_BYTES:
        raise ProtocolError("supervisor message is too large")
    return line


def decode(line: bytes) -> Message:
    try:
        _require(len(line) <= MAX_LINE_BYTES)
        body = json.loads(line)
        _require(type(body) is dict)
        cls = _TYPES[_text(body.pop("type"))]
        checks = _FIELDS[cls]
        _require(set(body) == {field.name for field in fields(cls)})
        return cls(**{name: check(body[name]) for name, check in checks.items()})
    except (ValueError, KeyError, TypeError, RecursionError):
        raise ProtocolError("invalid supervisor message") from None
