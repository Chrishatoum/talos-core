"""Every update is processed atomically: receipt, effect, reply and offset (findings 1, 5)."""

import re
from collections.abc import Iterator
from pathlib import Path

import pytest

from talos.command.messages import MAX_MESSAGE_CHARS
from talos.memory.database import Database
from tests.memory_world import memory_world
from tests.telegram_world import STRANGER, TelegramWorld, telegram_world


@pytest.fixture
def world(tmp_path: Path) -> Iterator[TelegramWorld]:
    with memory_world(tmp_path / "state") as memory:
        yield telegram_world(memory)


def goals(world: TelegramWorld) -> int:
    return int(str(world.memory.database.query("SELECT count(*) FROM goals")[0][0]))


def test_strangers_and_groups_are_ignored_silently(world: TelegramWorld) -> None:
    for update in (
        world.message("/task synthetic", user=STRANGER, chat=STRANGER),
        world.message("/task synthetic", chat=-100),
        world.message("/task synthetic", chat_type="group"),
        world.message("/task synthetic", user=STRANGER),
    ):
        assert world.send(update) is None
    assert goals(world) == 0
    assert world.replies() == []
    rows = world.memory.database.query("SELECT kind, outcome FROM telegram_updates")
    assert rows == [("ignored", "ignored")] * 4
    assert world.messaging.next_offset() == 5


def cells(database: Database) -> list[object]:
    tables = database.query("SELECT name FROM sqlite_master WHERE type = 'table'")
    return [
        cell
        for (name,) in tables
        for row in database.query(f"SELECT * FROM {name}")  # noqa: S608
        for cell in row
    ]


def test_stranger_ids_are_never_stored(world: TelegramWorld) -> None:
    """No stored value is the stranger's id, and no text holds it as a whole number. (A
    substring check matched digits inside an unrelated timestamp.)"""
    world.send(world.message("/start", user=STRANGER, chat=STRANGER))
    stored = cells(world.memory.database)
    assert STRANGER not in stored
    assert str(STRANGER) not in stored
    whole = re.compile(rf"(?<![0-9]){STRANGER}(?![0-9])")
    assert not [cell for cell in stored if isinstance(cell, str) and whole.search(cell)]


def test_receipt_effect_reply_and_offset_commit_together(
    world: TelegramWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    update = world.message("/task synthetic crash test", update_id=40)

    def crash(*args: object, **kwargs: object) -> None:
        raise KeyboardInterrupt  # the process dies after the effect, before the commit

    monkeypatch.setattr(world.messaging, "advance", crash)
    with pytest.raises(KeyboardInterrupt):
        world.send(update)
    assert goals(world) == 0
    assert world.memory.database.query("SELECT count(*) FROM telegram_updates") == [(0,)]
    assert world.replies() == []
    assert world.control.woken == 0
    monkeypatch.undo()
    world.send(update)  # Telegram redelivers the unconfirmed update after the restart
    world.send(update)
    assert goals(world) == 1
    assert len(world.replies()) == 1
    assert world.messaging.next_offset() == 41


def test_duplicate_repeats_no_effect(world: TelegramWorld) -> None:
    first = world.message("/task synthetic", update_id=7)
    world.send(first)
    world.send(first)
    world.send(world.message("/task synthetic", update_id=3))  # older than the offset
    assert goals(world) == 1
    assert len(world.replies()) == 1


def test_a_refused_effect_still_records_the_receipt_and_replies(world: TelegramWorld) -> None:
    world.send(world.message("/task restricted: synthetic body"))
    assert goals(world) == 0
    assert world.memory.database.query("SELECT outcome FROM telegram_updates") == [("refused",)]
    assert "restricted" in world.last().lower()
    assert "synthetic body" not in "".join(world.replies())


def test_after_commit_actions_run_only_after_the_commit(world: TelegramWorld) -> None:
    world.send(world.message("/task synthetic"))
    assert world.control.woken == 1


def test_every_command_replies_within_4096_characters(world: TelegramWorld) -> None:
    for n in range(40):
        world.service.submit(f"synthetic {n}")
    for command in (
        "/start",
        "/help",
        "/status",
        "/tasks",
        "/workers",
        "/limits",
        "/approvals",
        "/history",
        "/pause",
        "/resume",
        "/nonsense",
        "plain text",
    ):
        world.send(world.message(command))
    assert all(0 < len(text) <= MAX_MESSAGE_CHARS for text in world.replies())


def test_lists_are_capped_with_and_n_more(world: TelegramWorld) -> None:
    for n in range(14):
        world.service.submit(f"synthetic {n}")
    world.send(world.message("/tasks"))
    assert "and 4 more" in world.last()


def test_a_crash_inside_the_effect_records_nothing(
    world: TelegramWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(text: str) -> object:
        raise RuntimeError("unexpected")

    monkeypatch.setattr(world.service, "submit", broken)
    world.send(world.message("/task synthetic", update_id=9))
    assert world.memory.database.query("SELECT outcome FROM telegram_updates") == [("error",)]
    assert world.messaging.next_offset() == 10
    assert "went wrong" in world.last()


def test_no_incoming_text_is_stored_in_messaging_tables(world: TelegramWorld) -> None:
    world.send(world.message("/task synthetic-marker-text"))
    world.send(world.message("synthetic-marker-plain"))
    for table in ("telegram_updates", "telegram_outbox", "telegram_state"):
        dump = repr(world.memory.database.query(f"SELECT * FROM {table}"))  # noqa: S608
        assert "marker" not in dump


def test_outbox_rows_hold_parameters_never_rendered_text(world: TelegramWorld) -> None:
    """R3: a reply is stored as its template and plain parameters; the text is rendered only
    when it is sent."""
    import json

    from talos.command.messages import HELP_TEXT, Template, encode, render

    for command in ("/help", "/start", "/status", "/tasks"):
        world.send(world.message(command))
    rows = world.memory.database.query("SELECT template, params FROM telegram_outbox")
    assert len(rows) == 4
    for template, params in rows:
        decoded = json.loads(str(params))
        assert encode(Template(str(template)), decoded) == params
        rendered = render(str(template), str(params)).text
        assert rendered not in str(params)
    assert HELP_TEXT.splitlines()[0] not in repr(rows)


def test_a_reply_longer_than_telegram_allows_is_capped() -> None:
    from talos.command.messages import Template, encode, render

    entries = [{"task_id": f"{n:032x}", "status": "s" * 200} for n in range(50)]
    params = encode(Template.TASKS, {"entries": entries, "more": 0})
    text = render(Template.TASKS.value, params).text
    assert len(text) <= MAX_MESSAGE_CHARS
    assert text.endswith("…")
