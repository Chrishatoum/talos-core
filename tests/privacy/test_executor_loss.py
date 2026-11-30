"""When the evidence is missing, capacity stays held and TALOS signals nothing."""

import asyncio
import os
import shutil
import signal
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from talos.errors import DispatchError, LedgerError
from talos.forge.capacity import CapacityLimiter
from talos.forge.command import Timing
from talos.forge.executor import Execution, Executor
from talos.forge.ledger import RunLedger, RunPhase
from tests.execution_world import DESTINATION, ExecutionWorld, appeared, recording_signals
from tests.process_world import alive, recorded, remove, until

SUPERVISORS = Path(__file__).parents[1] / "fakes" / "supervisors.py"
REPOSITORY = Path(__file__).parents[2]
BEHAVIOURS = [
    "garbage",
    "closes-early",
    "gone-but-fails",
    "not-gone",
    "prepared-twice",
    "wrong-message",
    "silent",
]
IMPATIENT = Timing(
    term_grace_seconds=0.3,
    confirm_timeout_seconds=1.0,
    drain_timeout_seconds=0.3,
    report_timeout_seconds=0.5,
)


def test_killed_supervisor_holds_the_destination(execution: ExecutionWorld) -> None:
    async def scenario() -> tuple[Execution, list[str]]:
        task = asyncio.create_task(execution.execute("hang"))
        await appeared(lambda: recorded(execution.pid_dir))
        (record,) = execution.ledger.records()
        assert record.supervisor_pid is not None
        os.kill(record.supervisor_pid, signal.SIGKILL)
        with recording_signals() as calls:
            result = await asyncio.wait_for(task, 20)
        return result, calls

    result, calls = asyncio.run(scenario())
    (worker,) = recorded(execution.pid_dir)
    try:
        assert not result.cleanup_confirmed
        assert result.ending is None
        assert result.output == b""
        assert calls == []
        assert alive(worker)  # nobody signalled it
        execution.assert_held()
        assert execution.ledger.records()[0].phase is RunPhase.RELEASED
    finally:
        remove(worker)


@pytest.mark.parametrize("behaviour", BEHAVIOURS)
def test_bad_report_holds_and_sends_no_signal(
    execution: ExecutionWorld, tmp_path: Path, behaviour: str
) -> None:
    pid_file = tmp_path / "supervisor.pid"
    command = (sys.executable, "-I", "-S", str(SUPERVISORS), behaviour, str(pid_file))
    executor = execution.executor(timing=IMPATIENT, supervisor_command=command)

    async def scenario() -> tuple[Execution | None, list[str]]:
        task = asyncio.create_task(execution.execute("reply", executor=executor))
        with recording_signals() as calls:
            if behaviour == "silent":
                await appeared(pid_file.exists)
                await asyncio.sleep(0.05)
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await asyncio.wait_for(task, 20)
                return None, calls
            return await asyncio.wait_for(task, 20), calls

    result, calls = asyncio.run(scenario())
    try:
        assert calls == []
        assert recorded(execution.pid_dir) == []
        if result is not None:
            assert not result.cleanup_confirmed
        execution.assert_held()
    finally:
        if behaviour == "silent":
            # Still running, as it should be: TALOS does not signal it.
            assert executor.collect_finished() == 1
            remove_supervisor(int(pid_file.read_text()), executor)


def remove_supervisor(pid: int, executor: Any) -> None:
    os.kill(pid, signal.SIGKILL)
    assert until(lambda: executor.collect_finished() == 0)


def test_unremovable_workdir_holds(
    execution: ExecutionWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*args: Any, **kwargs: Any) -> None:
        raise PermissionError

    monkeypatch.setattr(shutil, "rmtree", refuse)
    result = execution.run("reply")
    assert not result.cleanup_confirmed
    execution.assert_held()


def test_record_that_cannot_be_created_starts_nothing(
    execution: ExecutionWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(destination_id: str) -> None:
        raise LedgerError("synthetic")

    monkeypatch.setattr(execution.ledger, "create", refuse)
    with pytest.raises(LedgerError):
        execution.run("reply")
    assert recorded(execution.pid_dir) == []


def test_killed_talos_process(tmp_path: Path, pid_dir: Path) -> None:
    state = tmp_path.resolve() / "state"
    state.mkdir(mode=0o700)
    driver = subprocess.Popen(
        [sys.executable, "-m", "tests.fakes.driver", str(state), str(pid_dir)],
        cwd=REPOSITORY,
    )
    try:
        assert until(lambda: recorded(pid_dir))
    finally:
        driver.kill()
        driver.wait(10)
    (worker,) = recorded(pid_dir)
    assert until(lambda: not alive(worker))  # the supervisor saw TALOS disappear

    ledger = RunLedger.open(state)
    try:
        (record,) = ledger.records()
        assert record.phase is RunPhase.RELEASED
        limiter = CapacityLimiter(ledger)
        assert limiter.is_held(DESTINATION)
        assert limiter.try_reserve(DESTINATION) is None

        def released() -> bool:
            try:
                ledger.release(record.run_id)
            except LedgerError:
                return False  # the supervisor may still be exiting
            return True

        assert until(released)
        assert ledger.records() == ()
    finally:
        ledger.close()


def test_restart_sends_no_signal(tmp_path: Path) -> None:
    state = tmp_path.resolve() / "state"
    state.mkdir(mode=0o700)
    first = RunLedger.open(state)
    record = first.create(DESTINATION)
    first.update(
        record.model_copy(
            update={"phase": RunPhase.RELEASED, "supervisor_pid": 99998, "worker_pgid": 99999}
        )
    )
    first.close()
    with recording_signals() as calls:
        second = RunLedger.open(state)
        limiter = CapacityLimiter(second)
        assert limiter.is_held(DESTINATION)
        second.close()
    assert calls == []


@pytest.mark.parametrize("own_ledger", [False, True])
def test_executor_refuses_a_limiter_that_ignores_its_records(
    tmp_path: Path, execution: ExecutionWorld, own_ledger: bool
) -> None:
    """Such a limiter would silently drop the holds left by earlier runs."""
    other_state = tmp_path.resolve() / "other-state"
    other_state.mkdir(mode=0o700)
    other = RunLedger.open(other_state) if own_ledger else None
    try:
        with pytest.raises(DispatchError):
            Executor(execution.ledger, CapacityLimiter(other))
    finally:
        if other is not None:
            other.close()
