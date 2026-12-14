"""The private control socket: owner commands reach a running TALOS (Task 11, D1, R4)."""

import asyncio
import io
import os
import re
import socket
import stat
from collections.abc import Iterator

import pytest

from talos.__main__ import main
from talos.command import control
from talos.command.messages import approval_buttons
from talos.config import Installation
from talos.errors import ConflictError, StateError
from talos.memory.recovery import open_memory
from tests.layout import Layout
from tests.serve_world import Running, installation, running, short_layout
from tests.unit.test_gate_service import awaiting, owner_config
from tests.unit.test_task_commands import world_of


@pytest.fixture
def layout() -> Iterator[Layout]:
    """Socket paths must be short, so these tests use a short temporary directory."""
    with short_layout() as built:
        yield built


def cli(layout: Layout, *arguments: str) -> int:
    config = str(layout.config / "talos.toml")
    return main([*arguments, "--config", config], env={}, package_dir=layout.package)


async def in_thread(layout: Layout, *arguments: str) -> int:
    """The CLI blocks on the socket, so it runs beside the service's event loop."""
    return await asyncio.to_thread(cli, layout, *arguments)


def query(run: Running, sql: str) -> list[tuple[object, ...]]:
    assert run.server.parts is not None
    return run.server.parts.memory.database.query(sql)


async def awaiting_owner(run: Running, layout: Layout, capsys: pytest.CaptureFixture[str]) -> str:
    """Submit through Telegram, approve each disclosure locally through the socket, and return
    the writer once its verified draft waits for the owner."""
    run.transport.type_message("/task synthetic plan for a week")
    approved: set[str] = set()

    def writer_waits() -> bool:
        return query(run, "SELECT acceptance FROM tasks WHERE kind = 'work'") == [
            ("awaiting_owner",)
        ]

    async def wait_for_a_decision() -> None:
        while not writer_waits() and not [
            row
            for row in query(
                run, "SELECT task_id FROM tasks WHERE wait_reason = 'awaiting_approval'"
            )
            if str(row[0]) not in approved
        ]:
            await asyncio.sleep(0.01)

    for _ in range(4):
        await asyncio.wait_for(wait_for_a_decision(), 10)
        if writer_waits():
            break
        for (task,) in query(
            run, "SELECT task_id FROM tasks WHERE wait_reason = 'awaiting_approval'"
        ):
            if str(task) in approved:
                continue
            capsys.readouterr()
            assert await in_thread(layout, "disclosure", "show", str(task)) == 0
            shown = re.search(
                r"disclosure request ([0-9a-f]{32})  code ([0-9a-f]{12})", capsys.readouterr().out
            )
            assert shown is not None
            assert await in_thread(layout, "disclosure", "approve", *shown.groups()) == 0
            approved.add(str(task))
    await run.until(writer_waits, 10)
    return str(query(run, "SELECT task_id FROM tasks WHERE kind = 'work'")[0][0])


def presented(run: Running) -> list[tuple[object, ...]]:
    return query(run, "SELECT request_id, presented_locally_at FROM review_requests")


def press_approve(run: Running) -> None:
    """The Approve button exactly as TALOS builds it for the open request."""
    [(request_id, digest)] = query(
        run, "SELECT request_id, digest FROM review_requests WHERE state = 'open'"
    )
    [(_, data), _reject] = approval_buttons(str(request_id), str(digest)[:12])
    run.transport.press(data)


def serve(layout: Layout) -> Installation:
    return installation(layout, level="independent_and_owner")


# -- the socket ------------------------------------------------------------------------------


def test_socket_is_private_and_checks_peer_uid(
    layout: Layout, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        async with running(serve(layout)) as run:
            path = control.socket_path(layout.state)
            info = path.lstat()
            assert stat.S_ISSOCK(info.st_mode)
            assert stat.S_IMODE(info.st_mode) == 0o600
            assert stat.S_IMODE(path.parent.lstat().st_mode) == 0o700
            assert info.st_uid == os.getuid()
            answer = await asyncio.to_thread(
                control.request, layout.state, {"type": "review_inbox"}
            )
            assert answer == {"ok": True, "text": "nothing waits for you"}

            monkeypatch.setattr(control, "peer_uid", lambda connection: os.getuid() + 1)
            with pytest.raises(StateError, match="no valid answer"):
                await asyncio.to_thread(control.request, layout.state, {"type": "review_inbox"})
            assert run.server.parts is not None
        assert not control.socket_path(layout.state).exists()

    asyncio.run(scenario())


def test_peer_uid_reads_the_connecting_user() -> None:
    left, right = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        assert control.peer_uid(left) == os.getuid()
    finally:
        left.close()
        right.close()


def test_unknown_request_types_are_refused(layout: Layout) -> None:
    async def scenario() -> None:
        async with running(serve(layout)):
            for payload in (
                {"type": "grants_issue", "destination": "sim-b"},
                {"type": "review_inbox", "extra": 1},
                {"type": "draft_show", "task": "../../etc/passwd"},
                {"type": "draft_approve", "request": "a" * 32, "code": "zz", "override": False},
                {"type": "draft_show", "task": "a" * 32, "version": True},
                ["review_inbox"],
            ):
                answer = await asyncio.to_thread(control.request, layout.state, payload)  # type: ignore[arg-type]
                assert answer is not None
                assert answer["ok"] is False

            def raw(data: bytes) -> bytes:
                connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                connection.settimeout(10)
                connection.connect(str(control.socket_path(layout.state)))
                connection.sendall(data)
                reply = connection.recv(65536)
                connection.close()
                return reply

            assert b"not valid JSON" in await asyncio.to_thread(raw, b"{not json\n")
            assert b"too large" in await asyncio.to_thread(
                raw, b'{"type": "' + b"x" * control.MAX_REQUEST + b'"}\n'
            )

    asyncio.run(scenario())


def test_validate_names_exact_fields() -> None:
    assert control.validate({"type": "review_inbox"}) == {"type": "review_inbox"}
    assert control.validate({"type": "disclosure_show", "task": "a" * 32}) == {
        "type": "disclosure_show",
        "task": "a" * 32,
        "grant_hours": 24,
    }
    for bad in (
        {"type": "disclosure_show", "task": "a" * 32, "grant_hours": 721},
        {"type": "draft_approve", "request": "a" * 32, "code": "a" * 12, "override": "yes"},
        {"type": "task_cancel", "task": "A" * 32},
        {"type": "draft_diff", "task": "a" * 32, "from": 0},
    ):
        with pytest.raises(ConflictError):
            control.validate(bad)


def test_no_network_listener(layout: Layout, monkeypatch: pytest.MonkeyPatch) -> None:
    opened: list[int] = []
    real = socket.socket.bind

    def bind(self: socket.socket, address: object) -> None:
        opened.append(self.family)
        real(self, address)  # type: ignore[arg-type]

    monkeypatch.setattr(socket.socket, "bind", bind)

    async def scenario() -> None:
        async with running(serve(layout)):
            pass

    asyncio.run(scenario())
    assert opened
    assert set(opened) == {socket.AF_UNIX}


def test_a_long_state_path_refuses_to_start_the_socket(
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    deep = tmp_path_factory.mktemp("x" * 60)
    server = control.ControlServer(deep / ("y" * 60), lambda request: {"text": ""})
    with pytest.raises(StateError, match="too long"):
        asyncio.run(server.start())


def test_a_shared_runtime_directory_is_refused(layout: Layout) -> None:
    runtime = layout.state / "runtime"
    runtime.mkdir(mode=0o700, exist_ok=True)
    runtime.chmod(0o755)
    server = control.ControlServer(layout.state, lambda request: {"text": ""})
    with pytest.raises(StateError, match="private"):
        asyncio.run(server.start())


# -- owner commands through the running service ----------------------------------------------


def test_draft_show_through_the_running_service_confirms_presentation_only_after_the_write(
    layout: Layout, capsys: pytest.CaptureFixture[str]
) -> None:
    async def scenario() -> None:
        async with running(serve(layout)) as run:
            writer = await awaiting_owner(run, layout, capsys)
            assert await in_thread(layout, "review", "inbox") == 0
            assert writer in capsys.readouterr().out
            assert await in_thread(layout, "draft", "show", writer) == 0
            out = capsys.readouterr().out
            [(request_id, presented_at)] = presented(run)
            assert str(request_id) in out
            assert presented_at is not None
            assert "--- draft v1 ---" in out

            press_approve(run)
            await run.until(
                lambda: query(run, "SELECT state FROM review_requests") == [("approved",)], 10
            )
            await run.until(
                lambda: (
                    query(run, "SELECT acceptance FROM tasks WHERE kind = 'work'")
                    == [("accepted",)]
                ),
                10,
            )

    asyncio.run(scenario())


def test_broken_pipe_leaves_presentation_unconfirmed(
    layout: Layout, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        async with running(serve(layout)) as run:
            writer = await awaiting_owner(run, layout, capsys)

            class Broken(io.StringIO):
                def write(self, text: str) -> int:
                    raise BrokenPipeError

            monkeypatch.setattr("sys.stdout", Broken())
            assert await in_thread(layout, "draft", "show", writer) == 1
            monkeypatch.undo()
            [(_, presented_at)] = presented(run)
            assert presented_at is None

            press_approve(run)
            refused = (
                "SELECT o.params FROM telegram_updates u JOIN telegram_outbox o"
                " ON o.outbox_id = u.reply_id WHERE u.kind = 'callback' AND u.outcome = 'refused'"
            )
            await run.until(lambda: bool(query(run, refused)), 10)
            assert "not_presented" in str(query(run, refused)[0][0])
            assert query(run, "SELECT state FROM review_requests") == [("open",)]

    asyncio.run(scenario())


def test_task_commands_reach_the_running_scheduler(layout: Layout) -> None:
    async def scenario() -> None:
        async with running(serve(layout)) as run:
            run.transport.type_message("/task synthetic plan for a week")
            waiting = "SELECT task_id FROM tasks WHERE wait_reason = 'awaiting_approval'"
            await run.until(lambda: bool(query(run, waiting)), 10)
            [(task,)] = query(run, waiting)
            assert await in_thread(layout, "task", "cancel", str(task)) == 0
            state = f"SELECT state FROM tasks WHERE task_id = '{task}'"  # noqa: S608
            assert query(run, state) == [("cancelled",)]

    asyncio.run(scenario())


# -- with TALOS stopped ----------------------------------------------------------------------


def test_commands_fall_back_to_the_database_when_stopped(
    layout: Layout, capsys: pytest.CaptureFixture[str]
) -> None:
    layout.write_config(owner_config(layout))
    memory = open_memory(layout.state)
    task = awaiting(world_of(layout, memory))
    memory.close()
    assert not control.socket_path(layout.state).exists()
    assert cli(layout, "draft", "show", task) == 0
    capsys.readouterr()
    memory = open_memory(layout.state)
    rows = memory.database.query("SELECT presented_locally_at FROM review_requests")
    memory.close()
    assert rows[0][0] is not None


def test_stopped_broken_pipe_leaves_presentation_unconfirmed(
    layout: Layout, monkeypatch: pytest.MonkeyPatch
) -> None:
    layout.write_config(owner_config(layout))
    memory = open_memory(layout.state)
    task = awaiting(world_of(layout, memory))
    memory.close()

    class Broken(io.StringIO):
        def write(self, text: str) -> int:
            raise BrokenPipeError

    monkeypatch.setattr("sys.stdout", Broken())
    assert cli(layout, "draft", "show", task) == 1
    monkeypatch.undo()
    memory = open_memory(layout.state)
    rows = memory.database.query("SELECT state, presented_locally_at FROM review_requests")
    memory.close()
    assert rows == [("open", None)]


def test_failed_presentation_confirms_nothing(
    layout: Layout, capsys: pytest.CaptureFixture[str]
) -> None:
    layout.write_config(owner_config(layout))
    memory = open_memory(layout.state)
    task = awaiting(world_of(layout, memory))
    digest = str(
        memory.database.query(
            "SELECT a.digest FROM artifacts a JOIN executions e ON e.execution_id = a.execution_id"
            " WHERE e.task_id = ? ORDER BY e.attempt DESC LIMIT 1",
            (task,),
        )[0][0]
    )
    memory.close()
    [stored] = [path for path in layout.state.rglob(f"*{digest}*") if path.is_file()]
    stored.chmod(0o600)
    stored.write_bytes(b"damaged")
    assert cli(layout, "draft", "show", task) == 1
    assert "damaged" in capsys.readouterr().err
    memory = open_memory(layout.state)
    rows = memory.database.query("SELECT presented_locally_at FROM review_requests")
    memory.close()
    assert all(row[0] is None for row in rows)
