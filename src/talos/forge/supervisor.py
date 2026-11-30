"""Own one process group, from its creation to the evidence that it is gone.

Run as ``python -I -m talos.forge.supervisor --control-fd N --report-fd M``. It reads
``Start``, creates a launcher in a new process group, reports ``Prepared``, and releases the
program only on ``Go``. It ends the group when the program exits, when the control pipe
closes (also if TALOS dies) or on a stop signal, and then reports ``Final``.

It signals only its own group, and only while it has not collected the group leader, so the
group id cannot have been reused. Standard library only.
"""

import argparse
import contextlib
import os
import select
import signal
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from types import FrameType

from talos.errors import ProtocolError
from talos.forge.processes import signal_group, wait_until_gone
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
from talos.forge.watch import Watcher

_LAUNCHER = str(Path(__file__).with_name("launcher.py"))
_NOTHING_STARTED = Final(Ending.NOT_STARTED, None, None, True)


class _StopRequested(BaseException):
    """A stop signal arrived while waiting."""


class _Signals:
    """Interrupt waits, and only waits, so that cleanup is never cut short."""

    def __init__(self) -> None:
        self._received = False
        self._interruptible = False

    def handle(self, signum: int, frame: FrameType | None) -> None:
        self._received = True
        if self._interruptible:
            self._interruptible = False
            raise _StopRequested

    def interruptible[T](self, wait: Callable[[], T]) -> T:
        self._interruptible = True
        try:
            if self._received:
                raise _StopRequested
            return wait()
        finally:
            self._interruptible = False


class _Control:
    """Lines from TALOS."""

    def __init__(self, descriptor: int) -> None:
        self.descriptor = descriptor
        self._buffer = b""

    def read(self) -> Message | None:
        """The next message, or None at end of file or on anything invalid."""
        while b"\n" not in self._buffer:
            if len(self._buffer) > MAX_LINE_BYTES:
                return None
            chunk = os.read(self.descriptor, MAX_LINE_BYTES)
            if not chunk:
                return None
            self._buffer += chunk
        line, _, self._buffer = self._buffer.partition(b"\n")
        try:
            return decode(line + b"\n")
        except ProtocolError:
            return None


def _report(descriptor: int, message: Message) -> None:
    with contextlib.suppress(OSError):  # TALOS is gone; there is nobody to tell
        os.write(descriptor, encode(message))


class _Group:
    """The launcher, which becomes the program, and its process group."""

    def __init__(self, start: Start, streams: tuple[int, int, int]) -> None:
        self.start = start
        go_read, self._go = os.pipe()
        self._status, status_write = os.pipe()
        try:
            self.process = subprocess.Popen(  # noqa: S603 - a fixed, trusted command
                [sys.executable, "-I", "-S", _LAUNCHER, str(go_read), str(status_write)],
                stdin=streams[0],
                stdout=streams[1],
                stderr=streams[2],
                pass_fds=(go_read, status_write),
                env={},
                process_group=0,
            )
        except OSError:
            os.close(self._go)
            os.close(self._status)
            raise
        finally:
            os.close(go_read)
            os.close(status_write)

    def release(self) -> bool:
        """Send go. Whether the program started."""
        try:
            os.write(self._go, encode(self.start))
        except OSError:
            return False
        finally:
            self._close_go()
        ready, _, _ = select.select([self._status], [], [], self.start.confirm_timeout_seconds)
        return bool(ready) and os.read(self._status, 1) == b""

    def end(self, watcher: Watcher, *, politely: bool) -> tuple[int | None, bool]:
        """Return the leader's exit code, if collected, and whether the group is gone."""
        pgid = self.process.pid
        timeout = self.start.confirm_timeout_seconds
        if self.process.returncode is not None:
            return self.process.returncode, False  # already collected: signal nothing
        if politely and not watcher.wait_exit(0):
            signal_group(pgid, signal.SIGTERM)
            watcher.wait_exit(self.start.term_grace_seconds)
        # Everything left in the group dies while the leader still reserves the id.
        signal_group(pgid, signal.SIGKILL)
        self._close_go()
        if not watcher.wait_exit(timeout):
            return None, False
        code = self.process.wait(timeout)
        # No signal from here on: the id may be reused once the group is empty.
        return code, wait_until_gone(pgid, timeout)

    def _close_go(self) -> None:
        if self._go >= 0:
            os.close(self._go)
            self._go = -1

    def close(self) -> None:
        self._close_go()
        os.close(self._status)


def supervise(
    control_fd: int,
    report_fd: int,
    *,
    streams: tuple[int, int, int] = (0, 1, 2),
    started: Callable[[], None] = lambda: None,
    signals: _Signals | None = None,
) -> None:
    """Handle one run. ``started`` runs once the launcher holds the program's streams."""
    signals = signals or _Signals()
    control = _Control(control_fd)
    try:
        start = signals.interruptible(control.read)
    except _StopRequested:
        start = None
    if not isinstance(start, Start):
        _report(report_fd, _NOTHING_STARTED)
        return
    try:
        group = _Group(start, streams)
    except OSError:
        _report(report_fd, Final(Ending.START_FAILED, None, None, True))
        return
    started()
    ending = Ending.NOT_STARTED
    result: tuple[int | None, bool] | None = None
    watcher: Watcher | None = None
    try:
        watcher = active = Watcher(group.process.pid, control_fd)
        _report(report_fd, Prepared(group.process.pid))
        politely = False
        try:
            if isinstance(signals.interruptible(control.read), Go):
                ending = Ending.STOPPED
                if not group.release():
                    ending = Ending.START_FAILED
                else:
                    # Anything more on the control pipe, including its end, means stop.
                    exited, _ = signals.interruptible(lambda: active.wait_either(None))
                    ending = Ending.EXITED if exited else Ending.STOPPED
                    politely = not exited
        except _StopRequested:
            politely = ending is Ending.STOPPED
        result = group.end(watcher, politely=politely)
    finally:
        if result is None:
            # Something unexpected: still end the group before leaving.
            fallback = watcher or Watcher(group.process.pid, control_fd)
            group.end(fallback, politely=False)
            watcher = fallback
        if watcher is not None:
            watcher.close()
        group.close()
    _report(report_fd, _final(ending, *result))


def _final(ending: Ending, code: int | None, gone: bool) -> Final:
    if ending in (Ending.NOT_STARTED, Ending.START_FAILED):
        return Final(ending, None, None, gone)
    if code is not None and code < 0:
        if ending is Ending.EXITED:
            ending = Ending.SIGNALED
        return Final(ending, None, -code, gone)
    return Final(ending, code, None, gone)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="talos.forge.supervisor")
    parser.add_argument("--control-fd", type=int, required=True)
    parser.add_argument("--report-fd", type=int, required=True)
    args = parser.parse_args(argv)
    signals = _Signals()
    for signum in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(signum, signals.handle)

    def release_streams() -> None:
        # Otherwise the executor would never see the end of the program's output.
        null = os.open(os.devnull, os.O_RDWR)
        for descriptor in (0, 1, 2):
            os.dup2(null, descriptor)
        os.close(null)

    supervise(args.control_fd, args.report_fd, started=release_streams, signals=signals)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
