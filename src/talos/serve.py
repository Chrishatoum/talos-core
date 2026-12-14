"""`talos serve`: the scheduler, Telegram poller, outbox sender, notifier and health file in one
process (D-059). Phase 7 runs simulated workers only (D-060).

Runtime files live in ``<state>/runtime/`` and never in ``<state>/runs/``, whose unexpected
entries would make the run ledger hold every destination (D-062). Shutdown on the first
SIGTERM or SIGINT: stop taking updates, let in-flight attempts finish for up to 30 seconds,
cancel the rest, flush the outbox for up to 5 seconds. A second signal skips the waiting.
"""

import asyncio
import contextlib
import json
import os
import signal
import sys
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from talos.command.control import ControlServer, RunningActions, owner_command
from talos.command.messages import Template, encode
from talos.command.notify import Notifier
from talos.command.outbox import OutboxSender
from talos.command.simulated import SimulatedTransport
from talos.command.telegram import (
    RetryAfter,
    TelegramInterface,
    TelegramTransport,
    TransportError,
)
from talos.config import Installation
from talos.errors import ConfigError, StateError
from talos.files import ensure_private_directory
from talos.forge.capacity import CapacityLimiter
from talos.forge.dispatcher import Dispatcher
from talos.forge.ledger import RunLedger
from talos.forge.simulated import SIMULATED_DESTINATIONS, SimulatedWorker, simulated_registry
from talos.gate.service import GateService
from talos.gate.workspace import GitRunner, Workspace, find_git
from talos.memory.messaging import MessagingStore
from talos.memory.recovery import Memory, open_memory
from talos.memory.retention import purge_messaging
from talos.memory.scheduling import SchedulingStore
from talos.memory.verification import VerificationStore
from talos.nexus.scheduler import Scheduler
from talos.nexus.simulated import simulated_routing
from talos.sentinel.authorizer import Clock, DisclosureAuthorizer, utc_now
from talos.sentinel.registry import PolicyRegistry
from talos.service import ApplicationService
from talos.vault.gateway import VaultReader

PRUNE_INTERVAL = timedelta(days=1)
HEALTH_FORMAT = 1
HEALTH_FILE = "serve-health.json"
HEALTH_INTERVAL = 15.0
STALE_AFTER = 60.0
IN_FLIGHT_WAIT = 30.0
OUTBOX_FLUSH = 5.0
POLL_TIMEOUT = 50
NOTIFY_INTERVAL = 2.0
MAX_BACKOFF = 60.0


def runtime_dir(state_root: Path) -> Path:
    path = state_root / "runtime"
    if not ensure_private_directory(path):
        raise StateError("the runtime directory must be private and owned by this user")
    return path


def write_health(path: Path, fields: dict[str, Any]) -> None:
    """Atomically replace the health file (0600). Ids, states, counts and times only."""
    temporary = path.with_name(path.name + ".tmp")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(descriptor, "w") as handle:
        json.dump(fields, handle, sort_keys=True)
    temporary.replace(path)


def read_health(state_root: Path, now: datetime) -> tuple[bool, dict[str, Any]]:
    """The health fields and whether they show a running, recently updated service."""
    path = state_root / "runtime" / HEALTH_FILE
    try:
        fields = json.loads(path.read_text())
    except (OSError, ValueError):
        return False, {}
    if not isinstance(fields, dict) or fields.get("format") != HEALTH_FORMAT:
        return False, {}
    try:
        updated = datetime.fromisoformat(str(fields["updated_at"]))
    except (KeyError, ValueError):
        return False, fields
    fresh = (now - updated).total_seconds() <= STALE_AFTER
    return fresh and fields.get("state") == "running", fields


@dataclass
class _Parts:
    memory: Memory
    ledger: RunLedger
    registry: PolicyRegistry
    capacity: CapacityLimiter
    scheduler: Scheduler
    service: ApplicationService
    messaging: MessagingStore
    workspace: Workspace
    interface: TelegramInterface | None = None
    outbox: OutboxSender | None = None
    notifier: Notifier | None = None
    closers: list[Callable[[], None]] = field(default_factory=list)


class _SchedulerControl:
    def __init__(self, scheduler: Scheduler) -> None:
        self._scheduler = scheduler

    def wake_owner(self) -> None:
        self._scheduler.wake_owner()

    def stop_workers(self, task_ids: tuple[str, ...]) -> None:
        self._scheduler.stop_workers(task_ids)


class Server:
    def __init__(
        self,
        installation: Installation,
        transport: TelegramTransport | None,
        *,
        live: bool = False,
        clock: Clock = utc_now,
        monotonic: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        in_flight_wait: float = IN_FLIGHT_WAIT,
        outbox_flush: float = OUTBOX_FLUSH,
        health_interval: float = HEALTH_INTERVAL,
        poll_timeout: int = POLL_TIMEOUT,
        notify_interval: float = NOTIFY_INTERVAL,
        notify_window: timedelta = timedelta(seconds=10),
        progress_interval: timedelta = timedelta(minutes=1),
        control: bool = True,
    ) -> None:
        config = installation.config
        if config.runtime.mode != "simulated":
            raise ConfigError("Phase 7 runs simulated workers only")
        if config.owner_id is None:
            raise ConfigError("talos serve needs owner_id in the configuration")
        telegram = config.telegram
        if telegram is not None and (
            not telegram.allowed_user_ids or not telegram.allowed_chat_ids
        ):
            raise ConfigError("telegram needs allowed_user_ids and allowed_chat_ids")
        if telegram is not None and transport is None:
            raise ConfigError("telegram is configured but no transport was given")
        self._installation = installation
        self._transport = transport if telegram is not None else None
        self._live = live
        self._clock = clock
        self._monotonic = monotonic
        self._sleep = sleep
        self._in_flight_wait = in_flight_wait
        self._outbox_flush = outbox_flush
        self._health_interval = health_interval
        self._poll_timeout = poll_timeout
        self._notify_interval = notify_interval
        self._notify_window = notify_window
        self._progress_interval = progress_interval
        self._control_enabled = control
        self._control: ControlServer | None = None
        self._draining = False
        self._started = clock()
        self._last_poll_ok: datetime | None = None
        self._last_poll_error: datetime | None = None
        self._last_prune: datetime | None = None
        self.parts: _Parts | None = None
        self.ready = asyncio.Event()

    # -- assembly -------------------------------------------------------------------------

    def _assemble(self) -> _Parts:
        installation = self._installation
        config = installation.config
        state = installation.roots.state
        owner = str(config.owner_id)
        workspace = Workspace(state / "workspace", None)
        memory = open_memory(state, self._clock, cleanup=workspace.remove_goal_dir)
        try:
            ledger = RunLedger.open(state)
        except BaseException:
            memory.close()
            raise
        try:
            # Only after the state guard accepted the state: held state gets no runtime files.
            runtime_dir(state)
        except BaseException:
            ledger.close()
            memory.close()
            raise
        registry = simulated_registry(config.domains, config.categories)
        capacity = CapacityLimiter(ledger)
        authorizer = DisclosureAuthorizer(registry, memory.grants, clock=self._clock)
        providers = {d.destination_id: SimulatedWorker() for d in SIMULATED_DESTINATIONS}
        dispatcher = Dispatcher(
            authorizer,
            VaultReader(installation.roots, {}),
            providers,
            memory.journal,
            clock=self._monotonic,
            capacity=capacity,
        )
        scheduling = SchedulingStore(memory.database, memory.content, self._clock)
        verification = VerificationStore(memory.database, memory.content, self._clock)
        scheduler = Scheduler(
            dispatcher,
            scheduling,
            memory.records,
            registry,
            simulated_routing(),
            capacity,
            self._clock,
            verification,
        )
        messaging = MessagingStore(memory.database, self._clock)
        scheduler.set_pause_source(lambda: self._draining or messaging.paused())
        telegram = config.telegram
        service = ApplicationService(
            memory,
            self._clock,
            owner,
            registry,
            submission=None if telegram is None else telegram.submission,
            control=_SchedulerControl(scheduler),
            capacity=capacity,
        )
        parts = _Parts(memory, ledger, registry, capacity, scheduler, service, messaging, workspace)
        if telegram is not None and self._transport is not None:
            chat = telegram.allowed_chat_ids[0]
            parts.interface = TelegramInterface(
                memory.database,
                service,
                messaging,
                allowed_users=frozenset(telegram.allowed_user_ids),
                allowed_chats=frozenset(telegram.allowed_chat_ids),
            )
            parts.outbox = OutboxSender(
                messaging, self._transport, clock=self._monotonic, sleep=self._sleep
            )
            parts.notifier = Notifier(
                memory.database,
                messaging,
                scheduling,
                self._clock,
                chat,
                owner_id=owner,
                window=self._notify_window,
                progress_interval=self._progress_interval,
            )
            self._restored_notice(memory, messaging, chat)
        return parts

    def _control_server(self, parts: _Parts) -> ControlServer:
        git = find_git()
        state = self._installation.roots.state
        gate = GateService(
            parts.memory,
            self._clock,
            str(self._installation.config.owner_id),
            Workspace(state / "workspace", None if git is None else GitRunner(git)),
            parts.registry,
        )
        actions = RunningActions(
            SchedulingStore(parts.memory.database, parts.memory.content, self._clock),
            VerificationStore(parts.memory.database, parts.memory.content, self._clock),
            parts.scheduler,
        )
        return ControlServer(state, lambda request: owner_command(gate, actions, request))

    def _restored_notice(self, memory: Memory, messaging: MessagingStore, chat: int) -> None:
        """After a Phase 8 restore, tell the owner once that recent commands may be lost."""
        with memory.database.transaction(outermost=True):
            if memory.database.query(
                "SELECT 1 FROM telegram_state WHERE singleton = 1 AND restored_notice = 1"
            ):
                messaging.enqueue(chat, Template.RESTORED.value, encode(Template.RESTORED, {}))
                memory.database.execute(
                    "UPDATE telegram_state SET restored_notice = 0 WHERE singleton = 1"
                )

    # -- running --------------------------------------------------------------------------

    async def run(self, stop: asyncio.Event, force: asyncio.Event | None = None) -> int:
        force = force or asyncio.Event()
        parts = self.parts = self._assemble()
        stopping = asyncio.Event()
        crashed = False
        try:
            if self._control_enabled:
                self._control = self._control_server(parts)
                await self._control.start()
            start = getattr(self._transport, "start", None)
            if start is not None:
                await start()
            self._health("running")
            workers: list[asyncio.Task[None]] = [
                asyncio.create_task(parts.scheduler.run(), name="scheduler"),
                asyncio.create_task(self._health_loop(stopping), name="health"),
            ]
            loops: list[asyncio.Task[None]] = []
            if parts.interface is not None and parts.outbox is not None:
                loops = [
                    asyncio.create_task(self._poll(stopping), name="poller"),
                    asyncio.create_task(parts.outbox.run(stopping), name="outbox"),
                    asyncio.create_task(self._notify(stopping), name="notifier"),
                ]
            self.ready.set()
            waiter = asyncio.create_task(stop.wait())
            done, _ = await asyncio.wait(
                [waiter, *workers, *loops], return_when=asyncio.FIRST_COMPLETED
            )
            crashed = waiter not in done
            waiter.cancel()
            await self._shutdown(parts, stopping, force, workers, loops)
        finally:
            if self._control is not None:
                await self._control.close()
            close = getattr(self._transport, "close", None)
            if close is not None:
                with contextlib.suppress(Exception):
                    await close()
            self._health("stopped")
            parts.ledger.close()
            parts.memory.close()
        return 1 if crashed else 0

    async def _shutdown(
        self,
        parts: _Parts,
        stopping: asyncio.Event,
        force: asyncio.Event,
        workers: list["asyncio.Task[None]"],
        loops: list["asyncio.Task[None]"],
    ) -> None:
        self._draining = True
        stopping.set()
        self._health("stopping")
        # The outbox may be sleeping out a 429 or a network backoff: stop every loop now and
        # flush only within OUTBOX_FLUSH below, so a stop stays bounded.
        for task in loops:
            task.cancel()
        deadline = self._monotonic() + self._in_flight_wait
        while parts.scheduler.in_flight() and not force.is_set():
            if self._monotonic() >= deadline:
                break
            await asyncio.sleep(0.05)
        await parts.scheduler.stop()
        for task in workers:
            task.cancel()
        await asyncio.gather(*workers, *loops, return_exceptions=True)
        if parts.outbox is not None and not force.is_set():
            with contextlib.suppress(TimeoutError, TransportError):
                await asyncio.wait_for(parts.outbox.drain(), self._outbox_flush)

    async def _poll(self, stopping: asyncio.Event) -> None:
        parts = self.parts
        if parts is None or parts.interface is None or self._transport is None:
            raise StateError("the poller started before the service was assembled")
        backoff = 0.0
        while not stopping.is_set():
            offset = parts.messaging.poll_offset()
            try:
                updates = await self._transport.get_updates(offset, self._poll_timeout)
            except RetryAfter as error:
                self._last_poll_error = self._clock()
                await self._sleep(max(1.0, float(error.seconds)))
                continue
            except TransportError:
                self._last_poll_error = self._clock()
                backoff = min(MAX_BACKOFF, max(1.0, backoff * 2))
                await self._sleep(backoff)
                continue
            backoff = 0.0
            self._last_poll_ok = self._clock()
            if offset is None and updates:
                with parts.memory.database.transaction(outermost=True):
                    parts.messaging.reanchor(min(update.update_id for update in updates))
            for update in sorted(updates, key=lambda u: u.update_id):
                processed = parts.interface.process(update)
                if update.kind == "callback" and update.callback_id and processed.answer:
                    with contextlib.suppress(TransportError):
                        await self._transport.answer_callback(update.callback_id, processed.answer)
            if updates and parts.outbox is not None:
                parts.outbox.wakeup.set()

    async def _notify(self, stopping: asyncio.Event) -> None:
        parts = self.parts
        if parts is None or parts.notifier is None or parts.outbox is None:
            raise StateError("the notifier started before the service was assembled")
        while not stopping.is_set():
            if parts.notifier.tick():
                parts.outbox.wakeup.set()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stopping.wait(), self._notify_interval)

    async def _health_loop(self, stopping: asyncio.Event) -> None:
        while not stopping.is_set():
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stopping.wait(), self._health_interval)
            if not stopping.is_set():
                self._prune()
                self._health("running")

    def _prune(self) -> None:
        """Messaging records once a day; content and history stay a manual purge."""
        parts = self.parts
        now = self._clock()
        if parts is None or (
            self._last_prune is not None and now - self._last_prune < PRUNE_INTERVAL
        ):
            return
        self._last_prune = now
        purge_messaging(parts.memory.database, now)

    def _health(self, state: str) -> None:
        parts = self.parts
        if parts is None:
            return
        try:
            paused = parts.messaging.paused()
            pending = len(parts.messaging.pending(1000))
        except StateError:
            paused, pending = False, -1
        fields = {
            "format": HEALTH_FORMAT,
            "pid": os.getpid(),
            "state": state,
            "started_at": self._started.isoformat(),
            "updated_at": self._clock().isoformat(),
            "runtime": "simulated",
            "telegram": "off"
            if self._transport is None
            else ("bot-api" if self._live else "simulated"),
            "paused": paused,
            "in_flight": len(parts.scheduler.in_flight()),
            "outbox_pending": pending,
            "last_poll_ok_at": None
            if self._last_poll_ok is None
            else self._last_poll_ok.isoformat(),
            "last_poll_error_at": None
            if self._last_poll_error is None
            else self._last_poll_error.isoformat(),
        }
        write_health(self._installation.roots.state / "runtime" / HEALTH_FILE, fields)


def build_transport(
    installation: Installation, *, console: bool, live: bool
) -> TelegramTransport | None:
    """The simulated transport unless both switches ask for the Bot API (D-063)."""
    telegram = installation.config.telegram
    if telegram is None:
        if live:
            raise ConfigError("--live-telegram needs a [telegram] section")
        return None
    if telegram.transport == "bot-api":
        if not live:
            raise ConfigError(
                'transport = "bot-api" also needs --live-telegram; the first live run needs'
                " your separate authorization"
            )
        return _bot_api(telegram.token_file)
    if live:
        raise ConfigError('--live-telegram needs transport = "bot-api" in [telegram]')
    output = (lambda text: print(text, flush=True)) if console else None
    return SimulatedTransport(telegram.allowed_user_ids[0], output)


def _bot_api(token_file: Path | None) -> TelegramTransport:
    from talos.command.botapi import BotApiTransport
    from talos.command.setup import read_token

    if token_file is None:
        raise ConfigError("telegram.token_file is required for the bot-api transport")
    return BotApiTransport(read_token(token_file))


def run_serve(installation: Installation, *, console: bool = False, live: bool = False) -> int:
    """Run until SIGTERM or SIGINT. Exit 0 after a clean stop, 1 after a fault."""
    transport = build_transport(installation, console=console, live=live)
    server = Server(installation, transport, live=live)

    async def main() -> int:
        loop = asyncio.get_running_loop()
        stop, force = asyncio.Event(), asyncio.Event()

        def signalled() -> None:
            (force if stop.is_set() else stop).set()

        for number in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(number, signalled)
        if console and isinstance(transport, SimulatedTransport):
            _read_console(loop, transport, stop)
        try:
            return await server.run(stop, force)
        finally:
            for number in (signal.SIGTERM, signal.SIGINT):
                loop.remove_signal_handler(number)
            with contextlib.suppress(ValueError, OSError):
                loop.remove_reader(sys.stdin.fileno())

    return asyncio.run(main())


def _read_console(
    loop: asyncio.AbstractEventLoop, transport: SimulatedTransport, stop: asyncio.Event
) -> None:
    def ready() -> None:
        line = sys.stdin.readline()
        if not line:
            loop.remove_reader(sys.stdin.fileno())
            stop.set()
            return
        text = line.rstrip("\n")
        if text.startswith("press "):
            transport.press(text.removeprefix("press ").strip())
        elif text:
            transport.type_message(text)

    loop.add_reader(sys.stdin.fileno(), ready)
