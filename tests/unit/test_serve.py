"""`talos serve`: assembly, health, shutdown and restart (Task 9, R1)."""

import asyncio
import json
import stat
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest

from talos.command.simulated import SimulatedTransport
from talos.config import load_installation
from talos.errors import ConfigError, StateError
from talos.forge.capacity import CapacityLimiter
from talos.forge.contract import ProviderReply
from talos.forge.ledger import RunLedger
from talos.serve import HEALTH_FILE, Server, read_health
from tests.layout import Layout
from tests.serve_world import OWNER_CHAT, installation, running, serve_config, short_layout


@pytest.fixture
def layout() -> Iterator[Layout]:
    """Socket paths must be short, so these tests use a short temporary directory."""
    with short_layout() as built:
        yield built


def test_serve_refuses_without_an_owner(layout: Layout) -> None:
    text = serve_config(layout).replace('owner_id = "owner"\n', "")
    built = load_installation(layout.write_config(text), package_dir=layout.package)
    with pytest.raises(ConfigError, match="owner_id"):
        Server(built, None)


def test_serve_refuses_telegram_without_a_transport(layout: Layout) -> None:
    with pytest.raises(ConfigError, match="transport"):
        Server(installation(layout), None)


def test_runtime_files_live_outside_runs(layout: Layout) -> None:
    async def scenario() -> None:
        async with running(installation(layout)) as run:
            await run.until(lambda: (layout.state / "runtime" / HEALTH_FILE).exists())

    asyncio.run(scenario())
    runtime = layout.state / "runtime"
    assert stat.S_IMODE(runtime.stat().st_mode) == 0o700
    assert stat.S_IMODE((runtime / HEALTH_FILE).stat().st_mode) == 0o600
    assert {p.name for p in (layout.state / "runs").iterdir()} <= {"lock", "log"}


def test_service_restart_preserves_execution_capacity(layout: Layout) -> None:
    async def once() -> None:
        async with running(installation(layout)) as run:
            run.transport.type_message("/status")
            await run.until(lambda: len(run.transport.sent) >= 1)

    asyncio.run(once())
    asyncio.run(once())
    ledger = RunLedger.open(layout.state)
    try:
        assert not ledger.unreadable
        capacity = CapacityLimiter(ledger)
        assert all(not capacity.is_held(d) for d in ("sim-local", "sim-cloud-1", "sim-cloud-2"))
        assert capacity.try_reserve("sim-local") is not None
    finally:
        ledger.close()


def test_health_file_is_private_and_holds_no_content(layout: Layout) -> None:
    async def scenario() -> None:
        async with running(installation(layout)) as run:
            run.transport.type_message("/task synthetic-health-marker")
            await run.until(lambda: len(run.transport.sent) >= 1)
            ok, fields = read_health(layout.state, datetime.now(UTC))
            assert ok
            assert fields["state"] == "running" and fields["telegram"] == "simulated"

    asyncio.run(scenario())
    text = (layout.state / "runtime" / HEALTH_FILE).read_text()
    assert "marker" not in text and str(OWNER_CHAT) not in text
    fields = json.loads(text)
    assert fields["state"] == "stopped"
    assert not read_health(layout.state, datetime.now(UTC))[0]
    assert not read_health(layout.state, datetime.now(UTC) + timedelta(minutes=5))[0]


def test_task_from_telegram_runs_on_simulated_workers(layout: Layout) -> None:
    async def scenario() -> None:
        async with running(installation(layout, level="checks")) as run:
            run.transport.type_message("/task synthetic plan for a week")
            await run.until(
                lambda: (
                    run.server.parts is not None
                    and run.server.parts.memory.database.query(
                        "SELECT state, acceptance FROM tasks"
                    )
                    == [("draft_ready", "accepted")]
                )
            )
            await run.until(lambda: any("✅" in text for text in run.texts()))

    asyncio.run(scenario())


def test_one_instance_per_state_root(layout: Layout) -> None:
    async def scenario() -> None:
        async with running(installation(layout)):
            other = Server(installation(layout), SimulatedTransport(OWNER_CHAT))
            with pytest.raises(StateError, match="another TALOS process"):
                await other.run(asyncio.Event())

    asyncio.run(scenario())


def test_paused_service_starts_nothing_until_resumed(layout: Layout) -> None:
    async def scenario() -> None:
        async with running(installation(layout, level="none")) as run:
            run.transport.type_message("/pause")
            await run.until(lambda: any("paused" in t for t in run.texts()))
            run.transport.type_message("/task synthetic")
            await run.until(lambda: any("submitted" in t for t in run.texts()))
            await asyncio.sleep(0.2)
            parts = run.server.parts
            assert parts is not None
            assert parts.memory.database.query("SELECT state FROM tasks") == [("pending",)]
            run.transport.type_message("/resume")
            await run.until(
                lambda: parts.memory.database.query("SELECT state FROM tasks") == [("draft_ready",)]
            )

    asyncio.run(scenario())


def test_sigterm_finishes_in_flight_then_stops(layout: Layout) -> None:
    finished: list[str] = []

    async def slow(*args: object) -> ProviderReply:
        await asyncio.sleep(0.3)
        finished.append("done")
        return ProviderReply("synthetic")

    async def scenario() -> None:
        async with running(installation(layout, level="none")) as run:
            parts = run.server.parts
            assert parts is not None
            for provider in parts.scheduler._dispatcher._providers.values():
                provider.run = slow  # type: ignore[method-assign,assignment]
            run.transport.type_message("/task synthetic")
            await run.until(lambda: bool(parts.scheduler.in_flight()))
        assert finished == ["done"]
        assert run.task.result() == 0

    asyncio.run(scenario())


def test_second_signal_cancels_at_once(layout: Layout) -> None:
    async def hang(*args: object) -> ProviderReply:
        await asyncio.sleep(60)
        return ProviderReply("never")

    async def scenario() -> None:
        built = installation(layout, level="none")
        transport = SimulatedTransport(OWNER_CHAT)
        server = Server(built, transport, poll_timeout=1, in_flight_wait=30.0)
        stop, force = asyncio.Event(), asyncio.Event()
        task = asyncio.create_task(server.run(stop, force))
        await server.ready.wait()
        assert server.parts is not None
        for provider in server.parts.scheduler._dispatcher._providers.values():
            provider.run = hang  # type: ignore[method-assign,assignment]
        transport.resume_after(server.parts.messaging.next_offset())
        transport.type_message("/task synthetic")
        while not server.parts.scheduler.in_flight():
            await asyncio.sleep(0.01)
        stop.set()
        await asyncio.sleep(0.1)
        force.set()
        assert await asyncio.wait_for(task, 3) == 0

    asyncio.run(scenario())


def test_live_telegram_needs_both_switches(layout: Layout) -> None:
    from talos.serve import build_transport

    simulated = installation(layout)
    with pytest.raises(ConfigError, match="bot-api"):
        build_transport(simulated, console=False, live=True)
    token = layout.config / "telegram-token"
    text = serve_config(layout).replace(
        "[telegram]\n", f'[telegram]\ntransport = "bot-api"\ntoken_file = "{token}"\n'
    )
    live = load_installation(layout.write_config(text), package_dir=layout.package)
    with pytest.raises(ConfigError, match="--live-telegram"):
        build_transport(live, console=False, live=False)


def test_health_command_reports_not_running(
    layout: Layout, capsys: pytest.CaptureFixture[str]
) -> None:
    from talos.__main__ import main

    path = layout.write_config(serve_config(layout))
    assert main(["health", "--config", str(path)], package_dir=layout.package) == 1
    assert "not running" in capsys.readouterr().out


def test_telegram_setup_command_prints_no_token(
    layout: Layout, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from talos.__main__ import main

    token = "123456789:" + "Q" * 35
    monkeypatch.setattr("getpass.getpass", lambda prompt: token)
    answers = iter(["777", ""])
    monkeypatch.setattr("builtins.input", lambda prompt: next(answers))
    path = layout.write_config(serve_config(layout))
    assert main(["telegram", "setup", "--config", str(path)], package_dir=layout.package) == 0
    captured = capsys.readouterr()
    assert token not in captured.out + captured.err
    assert "allowed_user_ids = [777]" in captured.out
    config_text = path.read_text()
    assert token not in config_text


def test_both_switches_build_the_bot_api_transport_without_contacting(layout: Layout) -> None:
    from talos.command.botapi import BotApiTransport
    from talos.serve import build_transport

    token = layout.config / "telegram-token"
    token.write_text("123456789:" + "Z" * 35 + "\n")
    token.chmod(0o600)
    text = serve_config(layout).replace(
        "[telegram]\n", f'[telegram]\ntransport = "bot-api"\ntoken_file = "{token}"\n'
    )
    live = load_installation(layout.write_config(text), package_dir=layout.package)
    built = build_transport(live, console=False, live=True)
    assert isinstance(built, BotApiTransport)
    assert "Z" * 35 not in repr(built)


def test_serve_prunes_old_messaging_records_daily(layout: Layout) -> None:
    built = installation(layout, level="none")
    moment = [datetime(2026, 1, 5, 9, tzinfo=UTC)]

    def clock() -> datetime:
        return moment[0]

    async def scenario() -> None:
        async with running(built, clock=clock) as run:
            run.transport.type_message("/status")
            receipts = "SELECT count(*) FROM telegram_updates"
            await run.until(lambda: run.server.parts.memory.database.query(receipts) == [(1,)])  # type: ignore[union-attr]
        moment[0] += timedelta(days=8)
        async with running(built, clock=clock) as run:
            await run.until(
                lambda: run.server.parts.memory.database.query(receipts) == [(0,)]  # type: ignore[union-attr]
            )
            assert run.server.parts is not None
            assert run.server.parts.messaging.next_offset() == 2

    asyncio.run(scenario())


def test_progress_notices_default_to_once_a_minute(layout: Layout) -> None:
    server = Server(installation(layout), SimulatedTransport(OWNER_CHAT))
    parts = server._assemble()
    try:
        assert parts.notifier is not None
        assert parts.notifier._progress == timedelta(minutes=1)
    finally:
        parts.ledger.close()
        parts.memory.close()


class RateLimited(SimulatedTransport):
    """Telegram answers every send with 429 and a long retry_after."""

    async def send(self, chat_id: int, text: str, buttons: tuple[tuple[str, str], ...]) -> None:
        from talos.command.telegram import RetryAfter

        self.attempts = getattr(self, "attempts", 0) + 1
        raise RetryAfter(40)


def test_shutdown_stays_bounded_while_telegram_rate_limits(layout: Layout) -> None:
    built = installation(layout, level="none")

    async def scenario() -> None:
        transport = RateLimited(OWNER_CHAT)
        server = Server(
            built,
            transport,
            health_interval=0.05,
            poll_timeout=1,
            in_flight_wait=0.5,
            outbox_flush=1.0,
            notify_window=timedelta(0),
        )
        stop = asyncio.Event()
        task = asyncio.create_task(server.run(stop))
        await asyncio.wait_for(server.ready.wait(), 5)
        assert server.parts is not None
        transport.resume_after(server.parts.messaging.next_offset())
        transport.type_message("/status")

        async def attempted() -> None:
            while not getattr(transport, "attempts", 0):
                await asyncio.sleep(0.01)

        await asyncio.wait_for(attempted(), 5)
        began = asyncio.get_running_loop().time()
        stop.set()
        await asyncio.wait_for(task, 10)
        assert asyncio.get_running_loop().time() - began < 4

    asyncio.run(scenario())


def test_a_quiet_week_reanchors_polling(layout: Layout) -> None:
    """After a week without updates Telegram numbers the next update at random, possibly
    below the stored offset; TALOS must still receive and answer it."""
    built = installation(layout, level="none")
    moment = [datetime(2026, 1, 5, 9, tzinfo=UTC)]

    def clock() -> datetime:
        return moment[0]

    async def scenario() -> None:
        async with running(built, clock=clock) as run:
            assert run.server.parts is not None
            with run.server.parts.memory.database.transaction():
                run.server.parts.messaging.advance(900)
            run.transport.resume_after(901)
            run.transport.type_message("/status")
            await run.until(lambda: len(run.transport.sent) == 1, 10)
        moment[0] += timedelta(days=8)
        async with running(built, clock=clock) as run:
            assert run.server.parts is not None
            run.transport.resume_after(37)  # Telegram's new, lower, random id
            run.transport.type_message("/status")
            await run.until(lambda: len(run.transport.sent) == 1, 10)
            assert run.server.parts.messaging.next_offset() == 38
            run.transport.type_message("/help")
            await run.until(lambda: len(run.transport.sent) == 2, 10)

    asyncio.run(scenario())
