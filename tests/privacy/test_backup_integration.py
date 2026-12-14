"""Phase 8 backups with Phase 6 drafts and Phase 7 Telegram state (integration).

Synthetic state only. A backup must hold the drafts, unimported edits, Git checkpoint
history, approval records and pending decisions exactly; leave out `runtime/`; refuse to
run while `talos serve` holds the state; and no Phase 7 entry point may run on maintained
or quarantined state."""

import asyncio
import hashlib
import os
import socket
import sqlite3
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest

from talos.__main__ import main
from talos.command import inbox
from talos.command.messages import Template, encode
from talos.errors import ConflictError, StateError
from talos.gate.service import GateService
from talos.gate.workspace import GitRunner, Workspace, find_git
from talos.memory.messaging import MessagingStore
from talos.memory.recovery import open_memory
from talos.operations.backup import backup, generate_key, quarantine, unseal
from talos.operations.snapshot import Snapshot, validate
from talos.serve import HEALTH_FILE, Server
from talos.state_guard import MAINTENANCE, QUARANTINE
from tests.fakes.telegram import FakeTransport
from tests.layout import Layout
from tests.serve_world import OWNER_CHAT, installation, running, short_layout
from tests.unit.test_gate_service import awaiting
from tests.unit.test_task_commands import world_of

RELEASE = "b" * 40
GIT = find_git()
needs_git = pytest.mark.skipif(GIT is None, reason="no git executable on this host")
EDIT = b"synthetic owner edit, not imported\n"
COMPARED = (
    "tasks",
    "executions",
    "artifacts",
    "verifications",
    "review_requests",
    "disclosure_requests",
    "grants",
    "workspace_goals",
    "workspace_commits",
    "workspace_checkouts",
    "workspace_cleanups",
    "telegram_updates",
    "telegram_outbox",
    "telegram_state",
)


@pytest.fixture
def layout() -> Iterator[Layout]:
    with short_layout() as built:
        yield built


@dataclass
class Prepared:
    task: str
    goal: str
    request: str
    keys: Path
    backups: Path


def prepare(layout: Layout) -> Prepared:
    """A draft waiting for the owner, presented locally, with checkpoints, an unimported
    edit and Telegram records; plus a live-looking runtime directory."""
    assert GIT is not None
    installation(layout)  # writes the serve configuration with owner and Telegram
    memory = open_memory(layout.state)
    world = world_of(layout, memory)
    task = awaiting(world)
    gate = GateService(
        memory, world.clock, "owner", Workspace(layout.state / "workspace", GitRunner(GIT))
    )
    goal = str(memory.database.query("SELECT goal_id FROM tasks WHERE task_id = ?", (task,))[0][0])
    gate.authorize(goal)
    _, request = gate.present(task)
    assert request is not None
    gate.confirm_presented(request)
    path = gate.checkout(task)
    path.write_bytes(EDIT)  # an edit the owner has not imported
    messaging = MessagingStore(memory.database, world.clock)
    with memory.database.transaction():
        reply = messaging.enqueue(OWNER_CHAT, Template.HELP.value, encode(Template.HELP, {}))
        messaging.record(41, "message", "handled", reply)
        messaging.advance(41)
    memory.close()
    runtime = layout.state / "runtime"
    runtime.mkdir(mode=0o700)
    (runtime / HEALTH_FILE).write_text('{"format": 1}')
    (runtime / HEALTH_FILE).chmod(0o600)
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    listener.bind(str(runtime / "control.sock"))
    listener.close()
    base = layout.state.parent
    keys, backups = base / "keys", base / "backups"
    for directory in (keys, backups):
        directory.mkdir(mode=0o700)
    generate_key(keys / "recovery")
    return Prepared(task, goal, request, keys, backups)


def rows(database: sqlite3.Connection, table: str) -> list[tuple[object, ...]]:
    return database.execute(f"SELECT * FROM {table} ORDER BY 1").fetchall()  # noqa: S608


def image(snapshot: Snapshot) -> sqlite3.Connection:
    import base64

    database = sqlite3.connect(":memory:")
    raw = base64.b64decode(snapshot.database_image)
    # Rollback header flags for the in-memory pager, as inspect_image does.
    database.deserialize(raw[:18] + b"\x01\x01" + raw[20:])
    database.execute("PRAGMA query_only=ON")
    return database


def files(root: Path, top: str) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted((root / top).rglob("*"))
        if path.is_file()
    }


@needs_git
def test_backup_holds_drafts_history_approvals_and_pending_decisions_exactly(
    layout: Layout,
) -> None:
    prepared = prepare(layout)
    original = sqlite3.connect(layout.state / "memory" / "talos.db")
    expected_rows = {table: rows(original, table) for table in COMPARED}
    original.close()
    expected_files = files(layout.state, "workspace")
    output = prepared.backups / "snapshot"

    backup(layout.state, output, prepared.keys / "recovery", RELEASE)

    snapshot = validate(
        unseal(output.read_bytes(), (prepared.keys / "recovery").read_bytes()), RELEASE
    )
    import base64

    stored = {
        entry.name: base64.b64decode(entry.payload)
        for entry in snapshot.entries
        if entry.kind == "file"
    }
    workspace = {name: data for name, data in stored.items() if name.startswith("workspace/")}
    assert workspace == expected_files
    draft = f"workspace/{prepared.goal}/{prepared.task}.md"
    assert workspace[draft] == EDIT
    assert any(name.startswith(f"workspace/{prepared.goal}/.git/objects/") for name in workspace)
    assert all(entry.mode & 0o077 == 0 for entry in snapshot.entries)
    assert not [entry.name for entry in snapshot.entries if entry.name.startswith("runtime")]

    restored = image(snapshot)
    for table in COMPARED:
        assert rows(restored, table) == expected_rows[table], table
    assert restored.execute(
        "SELECT state, acceptance FROM tasks WHERE task_id = ?", (prepared.task,)
    ).fetchall() == [("draft_ready", "awaiting_owner")]
    assert restored.execute(
        "SELECT state, presented_locally_at IS NOT NULL FROM review_requests WHERE request_id = ?",
        (prepared.request,),
    ).fetchall() == [("open", 1)]
    restored.close()

    quarantine(output, prepared.backups.parent / "restore", prepared.keys / "recovery", RELEASE)
    published = sorted(p.name for p in (prepared.backups.parent / "restore").iterdir())
    assert published == sorted([QUARANTINE, "snapshot.talos-backup", "verified"])
    assert hashlib.sha256(EDIT).hexdigest() not in "".join(published)


@needs_git
def test_backup_refuses_while_talos_serve_runs(layout: Layout) -> None:
    prepared = prepare(layout)
    for leftover in (layout.state / "runtime").iterdir():
        leftover.unlink()
    output = prepared.backups / "snapshot"

    async def scenario() -> None:
        async with running(installation(layout)):
            with pytest.raises(StateError):
                await asyncio.to_thread(
                    backup, layout.state, output, prepared.keys / "recovery", RELEASE
                )

    asyncio.run(scenario())
    assert not output.exists()


@pytest.mark.parametrize("marker", [MAINTENANCE, QUARANTINE])
def test_no_phase_7_entry_point_runs_on_held_state(
    layout: Layout, capsys: pytest.CaptureFixture[str], marker: str
) -> None:
    built = installation(layout)
    memory = open_memory(layout.state)
    memory.close()
    (layout.state / marker).write_text("synthetic hold")
    (layout.state / marker).chmod(0o600)
    before = sorted(p.name for p in layout.state.iterdir())

    transport = FakeTransport()  # the server must refuse before it polls or sends
    server = Server(built, transport)
    with pytest.raises(StateError):
        asyncio.run(server.run(asyncio.Event()))
    config = str(layout.config / "talos.toml")
    for command in (
        ["review", "inbox"],
        ["draft", "show", "a" * 32],
        ["disclosure", "show", "a" * 32],
        ["task", "retry", "a" * 32],
    ):
        assert main([*command, "--config", config], env={}, package_dir=layout.package) == 1
        assert "inhibited or quarantined" in capsys.readouterr().err
    assert not transport.sent and not transport.offsets, "never polled or sent"
    with pytest.raises(ConflictError):  # the browser inbox only relays to a running service
        inbox.perform(layout.state, {"type": "review_cards"})
    assert sorted(p.name for p in layout.state.iterdir()) == before, "nothing was created"


@needs_git
def test_an_older_shared_repository_is_refused_until_repaired(layout: Layout) -> None:
    prepared = prepare(layout)
    config = layout.state / "workspace" / prepared.goal / ".git" / "config"
    config.chmod(0o644)  # as Git wrote it before the owner-only umask
    output = prepared.backups / "snapshot"

    with pytest.raises(StateError, match="talos workspace repair"):
        backup(layout.state, output, prepared.keys / "recovery", RELEASE)
    assert not output.exists()
    assert not (layout.state / MAINTENANCE).exists(), "a known refusal must not hold state"

    assert GIT is not None
    memory = open_memory(layout.state)
    world = world_of(layout, memory)
    gate = GateService(
        memory, world.clock, "owner", Workspace(layout.state / "workspace", GitRunner(GIT))
    )
    assert gate.repair_workspace(prepared.goal) == 1
    memory.close()
    backup(layout.state, output, prepared.keys / "recovery", RELEASE)
    assert output.exists()


@needs_git
@pytest.mark.parametrize("entry", ["editor lock link", "hard link", "folder link"])
def test_unsafe_workspace_entries_refuse_without_holding_state(layout: Layout, entry: str) -> None:
    prepared = prepare(layout)
    goal = layout.state / "workspace" / prepared.goal
    if entry == "editor lock link":  # as Emacs leaves beside a file being edited
        (goal / f".#{prepared.task}.md").symlink_to("owner@host.12345")
    elif entry == "hard link":
        os.link(goal / f"{prepared.task}.md", layout.state.parent / "elsewhere.md")
    else:
        (goal / "linked").symlink_to(layout.state.parent, target_is_directory=True)
    output = prepared.backups / "snapshot"

    with pytest.raises(StateError, match="goal workspace"):
        backup(layout.state, output, prepared.keys / "recovery", RELEASE)
    assert not output.exists()
    assert not (layout.state / MAINTENANCE).exists(), "a known refusal must not hold state"


@pytest.mark.parametrize("marker", [MAINTENANCE, QUARANTINE])
def test_live_socket_refuses_marked_state(layout: Layout, marker: str) -> None:
    from talos.command import control

    async def scenario() -> None:
        runtime = layout.state / "runtime"
        runtime.mkdir(mode=0o700)
        calls: list[object] = []

        def handle(payload: object) -> dict[str, str]:
            calls.append(payload)
            return {"text": "unexpected"}

        server = control.ControlServer(layout.state, handle)
        await server.start()
        try:
            (layout.state / marker).write_text("synthetic")
            reader, writer = await asyncio.open_unix_connection(
                str(control.socket_path(layout.state))
            )
            try:
                writer.write(b'{"type":"review_inbox"}\n')
                await writer.drain()
                assert b"inhibited or quarantined" in await asyncio.wait_for(reader.read(), 3)
            finally:
                writer.close()
                await writer.wait_closed()
            assert not calls
            with pytest.raises(StateError, match="inhibited or quarantined"):
                await asyncio.to_thread(control.request, layout.state, {"type": "review_inbox"})
        finally:
            await server.close()

    asyncio.run(scenario())
