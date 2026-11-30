import json
from typing import Any

import pytest

from talos.errors import ProtocolError
from talos.forge.protocol import (
    MAX_LINE_BYTES,
    Ending,
    Final,
    Go,
    Message,
    Prepared,
    Start,
    decode,
    encode,
)

START = Start(
    executable="/usr/bin/true",
    arguments=("a", "b c"),
    environment=(("NAME", "value\nwith newline"),),
    cwd="/synthetic",
    cpu_seconds=1,
    file_size_bytes=2,
    open_files=3,
    term_grace_seconds=0.5,
    confirm_timeout_seconds=5.0,
)


@pytest.mark.parametrize(
    "message",
    [
        START,
        Go(),
        Prepared(2),
        Final(Ending.EXITED, 0, None, True),
        Final(Ending.SIGNALED, None, 9, False),
        Final(Ending.NOT_STARTED, None, None, True),
    ],
)
def test_messages_round_trip(message: Message) -> None:
    line = encode(message)
    assert line.endswith(b"\n")
    assert line.count(b"\n") == 1
    assert decode(line) == message


def altered(message: Message, **changes: Any) -> bytes:
    body = json.loads(encode(message))
    return json.dumps({**body, **changes}).encode() + b"\n"


FINAL = Final(Ending.EXITED, 0, None, True)


@pytest.mark.parametrize(
    "line",
    [
        b"",
        b"not json\n",
        b"\xff\n",
        b"[1]\n",
        b'{"type": "unknown"}\n',
        b'{"type": 1}\n',
        b'{"type": "prepared"}\n',
        altered(Prepared(2), extra=1),
        altered(Prepared(2), pgid="2"),
        altered(Prepared(2), pgid=True),
        altered(Prepared(2), pgid=1),
        altered(Prepared(2), pgid=2.0),
        altered(FINAL, group_gone=1),
        altered(FINAL, ending="finished"),
        altered(FINAL, exit_code="0"),
        altered(FINAL, signal=False),
        altered(START, arguments="a"),
        altered(START, arguments=[1]),
        altered(START, environment=[["NAME"]]),
        altered(START, term_grace_seconds=True),
        altered(START, term_grace_seconds="1"),
        b'{"type": "go"' + b" " * MAX_LINE_BYTES + b"}\n",
        b"[" * 20000 + b"\n",
    ],
)
def test_decode_refuses(line: bytes) -> None:
    with pytest.raises(ProtocolError) as caught:
        decode(line)
    assert str(caught.value) == "invalid supervisor message"
    assert caught.value.__cause__ is None
    assert caught.value.__suppress_context__ or caught.value.__context__ is None


def test_oversized_message_cannot_be_encoded() -> None:
    with pytest.raises(ProtocolError):
        encode(
            Start(
                executable="/usr/bin/true",
                arguments=("x" * MAX_LINE_BYTES,),
                environment=(),
                cwd="/synthetic",
                cpu_seconds=1,
                file_size_bytes=1,
                open_files=1,
                term_grace_seconds=1.0,
                confirm_timeout_seconds=1.0,
            )
        )
