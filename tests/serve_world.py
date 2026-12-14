"""Run `talos serve` in process with the simulated transport and workers. Nothing is real."""

import asyncio
import contextlib
import os
import shutil
import tempfile
from collections.abc import AsyncIterator, Callable, Iterator
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path

from talos.command.simulated import SimulatedTransport
from talos.config import Installation, load_installation
from talos.serve import Server
from tests.layout import Layout, make_layout

OWNER_CHAT = 4242


def _short_tmp() -> str:
    system = os.path.realpath(tempfile.gettempdir())
    return system if len(system) <= 40 else os.path.realpath("/tmp")  # noqa: S108 - short path


@contextlib.contextmanager
def short_layout() -> Iterator[Layout]:
    """A layout under a short temporary path: a Unix socket path is at most 104 bytes."""
    base = Path(tempfile.mkdtemp(prefix="t7-", dir=_short_tmp()))
    try:
        yield make_layout(base)
    finally:
        shutil.rmtree(base, ignore_errors=True)


def serve_config(
    layout: Layout, *, level: str = "independent_and_owner", telegram: bool = True
) -> str:
    text = layout.config_text().replace("[storage]", 'owner_id = "owner"\n\n[storage]')
    if telegram:
        text += (
            f"\n[telegram]\nallowed_user_ids = [{OWNER_CHAT}]\nallowed_chat_ids = [{OWNER_CHAT}]\n"
            '\n[telegram.submission]\nclassification = "internal"\ndomain = "university"\n'
            f'category = "deadlines"\ncriteria = ["Covers every listed exam", "Fits one week"]\n'
            f'review_level = "{level}"\n'
        )
    return text


def installation(layout: Layout, **options: object) -> Installation:
    return load_installation(
        layout.write_config(serve_config(layout, **options)),  # type: ignore[arg-type]
        package_dir=layout.package,
    )


@dataclass
class Running:
    server: Server
    transport: SimulatedTransport
    stop: asyncio.Event
    task: "asyncio.Task[int]"

    async def until(self, condition: Callable[[], bool], timeout: float = 5.0) -> None:
        async def wait() -> None:
            while not condition():
                await asyncio.sleep(0.01)

        await asyncio.wait_for(wait(), timeout)

    def texts(self) -> list[str]:
        return [text for _, text, _ in self.transport.sent]


@contextlib.asynccontextmanager
async def running(installation: Installation, **server_options: object) -> AsyncIterator[Running]:
    transport = SimulatedTransport(OWNER_CHAT)
    options: dict[str, object] = {
        "health_interval": 0.05,
        "notify_interval": 0.02,
        "poll_timeout": 1,
        "in_flight_wait": 2.0,
        "outbox_flush": 1.0,
        "notify_window": timedelta(0),
    }
    options.update(server_options)
    server = Server(installation, transport, **options)  # type: ignore[arg-type]
    stop = asyncio.Event()
    task = asyncio.create_task(server.run(stop))
    await asyncio.wait_for(server.ready.wait(), 5)
    assert server.parts is not None
    transport.resume_after(server.parts.messaging.next_offset())
    run = Running(server, transport, stop, task)
    try:
        yield run
    finally:
        stop.set()
        await asyncio.wait_for(task, 10)
