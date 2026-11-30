"""Learn that a process has exited without collecting it.

Standard library only. While a child is uncollected its id, and the id of a process group
it leads, cannot be reused. macOS uses ``kqueue``. The Linux ``pidfd`` path is unverified.
"""

import os
import select
import sys


class Watcher:
    """Watches one child process and the read end of a control pipe."""

    def __init__(self, pid: int, control_fd: int) -> None:
        self._control_fd = control_fd
        self._exited = False
        self._exit_fd = -1
        if sys.platform == "darwin":
            self._queue = select.kqueue()
            event = select.kevent(
                pid,
                filter=select.KQ_FILTER_PROC,
                flags=select.KQ_EV_ADD,
                fflags=select.KQ_NOTE_EXIT,
            )
            try:
                self._queue.control([event], 0, 0)
            except ProcessLookupError:
                self._exited = True  # already exited and not yet collected
            self._exit_fd = self._queue.fileno()
        elif sys.platform == "linux":
            self._exit_fd = os.pidfd_open(pid)
        else:
            raise OSError("process supervision is not supported on this platform")

    def wait_exit(self, timeout_seconds: float | None) -> bool:
        """Whether the process has exited, waiting at most this long. Ignores the pipe."""
        if not self._exited:
            ready, _, _ = select.select([self._exit_fd], [], [], timeout_seconds)
            self._exited = bool(ready)
        return self._exited

    def wait_either(self, timeout_seconds: float | None) -> tuple[bool, bool]:
        """Wait for either; return (process exited, control pipe readable or closed)."""
        watched = [self._control_fd] if self._exited else [self._exit_fd, self._control_fd]
        ready, _, _ = select.select(watched, [], [], 0 if self._exited else timeout_seconds)
        if self._exit_fd in ready:
            self._exited = True
        return self._exited, self._control_fd in ready

    def close(self) -> None:
        if sys.platform == "darwin":
            self._queue.close()
        elif self._exit_fd >= 0:
            os.close(self._exit_fd)
        self._exit_fd = -1
