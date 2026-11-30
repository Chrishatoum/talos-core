"""The owner's commands for held runs."""

import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from talos.__main__ import main
from talos.forge.ledger import RunLedger, RunPhase, RunRecord
from tests.layout import Layout

DESTINATION = "synthetic-cloud"
UNUSED = 99_999_999  # above any process id on macOS or Linux


@pytest.fixture
def sleeper() -> "Iterator[subprocess.Popen[bytes]]":
    process = subprocess.Popen(
        [sys.executable, "-I", "-S", "-c", "import time; time.sleep(60)"],
        start_new_session=True,
    )
    yield process
    process.kill()
    process.wait(10)


def held(layout: Layout, worker: int = UNUSED) -> RunRecord:
    ledger = RunLedger.open(layout.state)
    record = ledger.create(DESTINATION).model_copy(
        update={"phase": RunPhase.RELEASED, "supervisor_pid": UNUSED, "worker_pgid": worker}
    )
    ledger.update(record)
    ledger.close()
    return record


def records(layout: Layout) -> tuple[RunRecord, ...]:
    ledger = RunLedger.open(layout.state)
    try:
        return ledger.records()
    finally:
        ledger.close()


def runs(layout: Layout, *arguments: str) -> int:
    config = str(layout.write_config())
    return main(["runs", *arguments, "--config", config], env={}, package_dir=layout.package)


def test_list_shows_records_and_probe_states(
    layout: Layout, sleeper: "subprocess.Popen[bytes]", capsys: pytest.CaptureFixture[str]
) -> None:
    record = held(layout, worker=sleeper.pid)
    assert runs(layout, "list") == 0
    out = capsys.readouterr().out
    for text in (record.run_id, DESTINATION, "released", record.created_at.isoformat()):
        assert text in out
    assert f"supervisor {UNUSED}: gone" in out
    assert f"program {sleeper.pid}: present" in out
    assert str(layout.base) not in out


def test_list_with_nothing_held(layout: Layout, capsys: pytest.CaptureFixture[str]) -> None:
    assert runs(layout, "list") == 0
    assert "no held runs" in capsys.readouterr().out


def test_release_succeeds_when_gone(layout: Layout, capsys: pytest.CaptureFixture[str]) -> None:
    record = held(layout)
    assert runs(layout, "release", record.run_id) == 0
    assert record.run_id in capsys.readouterr().out
    assert records(layout) == ()


def test_release_refuses_when_present(
    layout: Layout, sleeper: "subprocess.Popen[bytes]", capsys: pytest.CaptureFixture[str]
) -> None:
    record = held(layout, worker=sleeper.pid)
    assert runs(layout, "release", record.run_id) == 1
    error = capsys.readouterr().err
    assert "still held" in error
    assert f"process group {sleeper.pid} is present" in error
    assert records(layout) == (record,)
    assert sleeper.poll() is None  # nothing was signalled


@pytest.mark.parametrize("arguments", [("list",), ("release", "0" * 32)])
def test_refused_while_talos_holds_the_lock(
    layout: Layout, capsys: pytest.CaptureFixture[str], arguments: tuple[str, ...]
) -> None:
    ledger = RunLedger.open(layout.state)
    try:
        assert runs(layout, *arguments) == 1
    finally:
        ledger.close()
    assert "another TALOS process" in capsys.readouterr().err


def test_release_of_an_unknown_run(layout: Layout, capsys: pytest.CaptureFixture[str]) -> None:
    assert runs(layout, "release", "0" * 32) == 1
    assert "unknown run" in capsys.readouterr().err


def test_no_override_option(layout: Layout) -> None:
    record = held(layout)
    with pytest.raises(SystemExit) as caught:
        runs(layout, "release", record.run_id, "--force")
    assert caught.value.code == 2
    assert records(layout) == (record,)


def test_unreadable_entries_are_reported(
    layout: Layout, capsys: pytest.CaptureFixture[str]
) -> None:
    record = held(layout)
    (layout.state / "runs" / "notes.txt").write_text("synthetic")
    assert runs(layout, "list") == 1
    captured = capsys.readouterr()
    assert record.run_id in captured.out
    assert "every destination is held" in captured.err


def test_config_defaults_to_the_environment(layout: Layout, tmp_path: Path) -> None:
    config = str(layout.write_config())
    env = {"TALOS_CONFIG": config}
    assert main(["runs", "list"], env=env, package_dir=layout.package) == 0
    assert main(["runs", "list"], env={}, package_dir=layout.package) == 1
