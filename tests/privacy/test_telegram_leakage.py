"""Nothing submitted, drafted or secret leaves the process through Telegram, logs or health
(Task 12). Simulated transport and workers only."""

import asyncio
import logging
from collections.abc import Iterator

import pytest

from talos.__main__ import main
from talos.command.setup import setup_telegram
from talos.forge.simulated import SIMULATED_DRAFT
from talos.serve import HEALTH_FILE
from tests.layout import Layout
from tests.serve_world import (
    awaiting_owner,
    in_thread,
    installation,
    query,
    running,
    serve_config,
    short_layout,
)

MARKER = "zq-synthetic-marker-41f7"
TOKEN = "987654321:" + "T" * 35  # synthetic, shaped like a token, never valid


@pytest.fixture
def layout() -> Iterator[Layout]:
    with short_layout() as built:
        yield built


def test_no_content_goal_text_or_token_leaves_the_process(
    layout: Layout, capsys: pytest.CaptureFixture[str], caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    draft = SIMULATED_DRAFT.decode()[:40]
    seen: list[str] = []

    async def scenario() -> None:
        async with running(installation(layout)) as run:
            run.transport.type_message(f"/task {MARKER} plan for a week")
            writer = await awaiting_owner(run, layout, capsys, submit=False)
            assert await in_thread(layout, "draft", "show", writer) == 0
            assert draft in capsys.readouterr().out, "the owner sees the draft locally"
            for command in ("/status", "/tasks", "/approvals", "/history", "/workers", "/limits"):
                run.transport.type_message(command)
            await run.until(lambda: len(run.transport.sent) >= 8, 10)
            for _, text, buttons in run.transport.sent:
                seen.append(text)
                seen.extend(f"{label} {data}" for label, data in buttons)
            seen.extend(str(answer) for answer in run.transport.answers)
            for table in ("telegram_updates", "telegram_outbox", "telegram_state"):
                seen.extend(str(row) for row in query(run, f"SELECT * FROM {table}"))  # noqa: S608
            seen.append((layout.state / "runtime" / HEALTH_FILE).read_text())

    asyncio.run(scenario())
    seen.append(caplog.text)
    everything = "\n".join(seen)
    assert MARKER not in everything
    assert draft not in everything
    assert "plan for a week" not in everything


def test_the_token_never_appears_in_output_config_or_health(
    layout: Layout, capsys: pytest.CaptureFixture[str], caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    lines = iter(["4242", ""])
    result = setup_telegram(
        layout.config, read_secret=lambda prompt: TOKEN, read_line=lambda prompt: next(lines)
    )
    text = serve_config(layout).replace(
        "[telegram]\n", f'[telegram]\ntransport = "bot-api"\ntoken_file = "{result.token_file}"\n'
    )
    config = layout.write_config(text)
    # Without --live-telegram the Bot API transport is refused before anything is read or sent.
    assert main(["serve", "--config", str(config)], package_dir=layout.package) == 2
    assert main(["health", "--config", str(config)], package_dir=layout.package) == 1
    captured = capsys.readouterr()
    exposed = [captured.out, captured.err, caplog.text, config.read_text()]
    exposed += [path.read_text() for path in (layout.state / "runtime").glob("*") if path.is_file()]
    assert all(TOKEN not in part and TOKEN.split(":")[1] not in part for part in exposed)
    assert (layout.config / "telegram-token").read_text() == TOKEN + "\n"
