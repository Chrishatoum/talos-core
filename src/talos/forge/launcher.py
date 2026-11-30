"""A trusted stub that becomes the approved program.

Run as ``python -I -S launcher.py <go_fd> <status_fd>``. It reads one ``Start`` line from the
go pipe; if the pipe closes first, nothing runs. Then it applies the limits, restores default
signals and replaces itself with the program, keeping its process id and group. A failure
writes one byte to the status pipe; success closes that pipe with nothing written.

Standard library only. It never writes to standard output or error.
"""

import os
import resource
import signal
import sys

if __name__ == "__main__":
    # Run as a file, without site packages: make the package that holds this file importable.
    sys.path.append(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))  # noqa: PTH100, PTH120

from talos.forge.protocol import MAX_LINE_BYTES, Start, decode

START_FAILED = b"F"
_FAILURE_EXIT = 127
_SIGNALS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP, signal.SIGPIPE, signal.SIGXFSZ)


def _read_line(descriptor: int) -> bytes | None:
    line = b""
    while not line.endswith(b"\n"):
        chunk = os.read(descriptor, MAX_LINE_BYTES)
        if not chunk:
            return None
        line += chunk
        if len(line) > MAX_LINE_BYTES:
            raise ValueError("start message is too large")
    return line


def _limit(kind: int, value: int) -> None:
    """Lower a limit to ``value``, keeping one that is already lower."""
    bounds = [b for b in resource.getrlimit(kind) if b != resource.RLIM_INFINITY]
    target = min([value, *bounds])
    resource.setrlimit(kind, (target, target))


def _become(start: Start) -> None:
    _limit(resource.RLIMIT_CPU, start.cpu_seconds)
    _limit(resource.RLIMIT_FSIZE, start.file_size_bytes)
    _limit(resource.RLIMIT_NOFILE, start.open_files)
    _limit(resource.RLIMIT_CORE, 0)
    for signum in _SIGNALS:
        signal.signal(signum, signal.SIG_DFL)
    os.chdir(start.cwd)
    os.execve(  # noqa: S606 - a fixed, approved program without a shell
        start.executable, [start.executable, *start.arguments], dict(start.environment)
    )


def main(argv: list[str]) -> int:
    go_fd, status_fd = int(argv[0]), int(argv[1])
    try:
        os.set_inheritable(status_fd, False)  # success closes it
        line = _read_line(go_fd)
        os.close(go_fd)
        if line is None:
            return 0
        start = decode(line)
        if not isinstance(start, Start):
            raise ValueError("expected a start message")
        _become(start)
    except BaseException:  # nothing may reach the program's output or error
        os.write(status_fd, START_FAILED)
    return _FAILURE_EXIT


if __name__ == "__main__":
    os._exit(main(sys.argv[1:]))
