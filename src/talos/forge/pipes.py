"""Pipe ends that the executor reads, writes and can always close.

Each operation waits for the descriptor to be ready, which also lets other work on the
event loop run between chunks, however fast the other side is.
"""

import asyncio
import os

CHUNK_BYTES = 64 * 1024


class PipeEnd:
    """One non-blocking descriptor. Closing it more than once has no further effect."""

    def __init__(self, descriptor: int) -> None:
        os.set_blocking(descriptor, False)
        self._descriptor = descriptor
        self._buffer = b""

    def close(self) -> None:
        if self._descriptor >= 0:
            os.close(self._descriptor)
            self._descriptor = -1

    async def read(self) -> bytes:
        """The next chunk, or ``b""`` at end of file."""
        while True:
            await self._ready(write=False)
            try:
                return os.read(self._descriptor, CHUNK_BYTES)
            except BlockingIOError:
                continue

    async def read_line(self, limit: int) -> bytes:
        """One line with its newline, or ``b""`` at end of file or past ``limit`` bytes."""
        while b"\n" not in self._buffer:
            if len(self._buffer) > limit:
                return b""
            chunk = await self.read()
            if not chunk:
                return b""
            self._buffer += chunk
        line, newline, self._buffer = self._buffer.partition(b"\n")
        return line + newline

    async def write(self, data: bytes) -> bool:
        """Write everything. False if the reader has gone."""
        view = memoryview(data)
        while view:
            await self._ready(write=True)
            try:
                view = view[os.write(self._descriptor, view) :]
            except BlockingIOError:
                continue
            except BrokenPipeError:
                return False
        return True

    async def _ready(self, *, write: bool) -> None:
        descriptor = self._descriptor
        if descriptor < 0:
            raise OSError("the pipe is closed")
        loop = asyncio.get_running_loop()
        ready: asyncio.Future[None] = loop.create_future()

        def wake() -> None:
            if not ready.done():
                ready.set_result(None)

        add = loop.add_writer if write else loop.add_reader
        remove = loop.remove_writer if write else loop.remove_reader
        add(descriptor, wake)
        try:
            await ready
        finally:
            remove(descriptor)
