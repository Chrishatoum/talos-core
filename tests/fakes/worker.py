"""The one fake program. Standard library only; it never uses the network.

Run as ``python -I -S worker.py <mode>``. It records its process id, and any child's, as
files in ``FAKE_PID_DIR`` so that tests can check nothing is left behind.
"""

import json
import os
import resource
import signal
import sys
import time
from pathlib import Path

CHATTER = b"x" * 65536


def record(name: str) -> None:
    directory = os.environ.get("FAKE_PID_DIR")
    if directory:
        temporary = Path(directory) / f"{os.getpid()}.{name}.tmp"
        temporary.write_text(str(os.getpid()))
        temporary.rename(Path(directory) / f"{name}.{os.getpid()}")


def hang() -> None:
    while True:
        time.sleep(60)


def say(data: bytes) -> None:
    sys.stdout.buffer.write(data)
    sys.stdout.buffer.flush()


def close_output() -> None:
    os.close(1)
    os.close(2)


def child(*, escape: bool = False, keep_pipes: bool = True) -> None:
    """Fork a child that outlives the caller unless something kills it."""
    ready, done = os.pipe()
    if os.fork() == 0:
        os.close(ready)
        if escape:
            os.setsid()
        if not keep_pipes:
            close_output()
        record("escapee" if escape else "child")
        os.write(done, b"1")
        os.close(done)
        hang()
    os.close(done)
    os.read(ready, 1)  # do not continue before the child is set up
    os.close(ready)


def report() -> None:
    names = ("SIGINT", "SIGTERM", "SIGHUP", "SIGPIPE", "SIGXFSZ")
    limits = ("RLIMIT_CPU", "RLIMIT_FSIZE", "RLIMIT_NOFILE", "RLIMIT_CORE")
    found = []
    for descriptor in range(256):
        try:
            os.fstat(descriptor)
        except OSError:
            continue
        found.append(descriptor)
    ignored = [n for n in names if signal.getsignal(getattr(signal, n)) == signal.SIG_IGN]
    body = {
        "environment": dict(os.environ),
        "cwd": str(Path.cwd()),
        "descriptors": found,
        "ignored": ignored,
        "limits": {n: resource.getrlimit(getattr(resource, n)) for n in limits},
        "pid": os.getpid(),
        "pgid": os.getpgrp(),
    }
    say(json.dumps(body).encode())


def main(mode: str) -> int:
    if mode == "report":
        report()  # before record(), and before the interpreter changes any signal
        record("worker")
        return 0
    if mode == "ignore-term":
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
    record("worker")
    match mode:
        case "reply":
            say(b"synthetic draft")
        case "show-record":
            records = Path(os.environ["FAKE_RUNS"]).glob("*.json")
            body = {"records": [json.loads(p.read_text()) for p in records], "pgid": os.getpgrp()}
            say(json.dumps(body).encode())
        case "echo-input":
            say(sys.stdin.buffer.read())
        case "exit-3" | "exit-4" | "exit-5" | "exit-9":
            say(b"synthetic partial output")
            return int(mode.removeprefix("exit-"))
        case "kill-self":
            os.kill(os.getpid(), signal.SIGKILL)
        case "hang" | "ignore-term":
            say(b"partial")
            hang()
        case "flood-output":
            while True:
                say(CHATTER)
        case "flood-error":
            for _ in range(64):
                sys.stderr.buffer.write(CHATTER)
            sys.stderr.buffer.flush()
            say(b"synthetic draft")
        case "never-read":
            say(b"synthetic draft")
        case "close-output":
            close_output()
            hang()
        case "bad-utf8":
            say(b"\xff\xfe")
        case "empty":
            pass
        case "child-then-hang":
            child()
            hang()
        case "child-then-exit":
            child(keep_pipes=False)
            say(b"synthetic draft")
        case "child-holds-pipe":
            child()
            say(b"synthetic draft")
        case "escape-holding-pipe":
            child(escape=True)
            say(b"synthetic draft")
        case "escape-closed":
            child(escape=True, keep_pipes=False)
            say(b"synthetic draft")
        case _:
            return 64
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1]))
