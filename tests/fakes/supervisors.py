"""Misbehaving stand-ins for the supervisor. None of them starts a program.

Run as ``python -I -S supervisors.py <behaviour> [argument] --control-fd N --report-fd M``.
"""

import json
import os
import sys
import time
from pathlib import Path

NOTHING = {"type": "final", "ending": "not_started", "exit_code": None, "signal": None}


def line(body: dict[str, object]) -> bytes:
    return json.dumps(body).encode() + b"\n"


def main(argv: list[str]) -> int:
    behaviour = argv[0]
    control = int(argv[argv.index("--control-fd") + 1])
    report = int(argv[argv.index("--report-fd") + 1])
    if behaviour == "late":
        # Become the real supervisor once the gate file exists.
        gate = Path(argv[1])
        gate.with_name("waiting").write_text(str(os.getpid()))
        while not gate.exists():
            time.sleep(0.01)
        os.execv(  # noqa: S606
            sys.executable, [sys.executable, "-I", "-m", "talos.forge.supervisor", *argv[2:]]
        )
    os.read(control, 65536)  # the start message
    match behaviour:
        case "garbage":
            os.write(report, b"not a message\n")
        case "closes-early":
            pass
        case "gone-but-fails":
            os.write(report, line({**NOTHING, "group_gone": True}))
            return 1
        case "not-gone":
            os.write(report, line({**NOTHING, "group_gone": False}))
        case "prepared-twice":
            os.write(report, line({"type": "prepared", "pgid": 999999}) * 2)
            time.sleep(0.2)
        case "wrong-message":
            os.write(report, line({"type": "go"}))
        case "silent":
            Path(argv[1]).write_text(str(os.getpid()))
            while True:
                time.sleep(60)
        case _:
            return 64
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
