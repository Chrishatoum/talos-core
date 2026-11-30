"""Cancellation at every stage must clean up before it reaches the caller."""

import asyncio
import sys
from pathlib import Path

import pytest

from talos.forge.executor import Execution, Executor
from talos.forge.ledger import RunPhase, RunRecord
from tests.execution_world import ExecutionWorld, appeared
from tests.process_world import alive, recorded, until

SUPERVISORS = Path(__file__).parents[1] / "fakes" / "supervisors.py"


def nothing_running(execution: ExecutionWorld) -> bool:
    return not any(alive(pid) for pid in recorded(execution.pid_dir))


async def cancelled(task: "asyncio.Task[Execution]") -> None:
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 30)


def test_cancel_before_the_supervisor_exists(execution: ExecutionWorld) -> None:
    async def scenario() -> None:
        task = asyncio.create_task(execution.execute("hang"))
        await asyncio.sleep(0)  # the caller is waiting; the run has not begun
        task.cancel()
        await cancelled(task)

    asyncio.run(scenario())
    assert recorded(execution.pid_dir) == []
    execution.assert_released()


def test_cancel_before_prepared(execution: ExecutionWorld, tmp_path: Path) -> None:
    gate = tmp_path / "gate"
    executor = execution.executor(
        supervisor_command=(
            sys.executable,
            "-I",
            "-S",
            str(SUPERVISORS),
            "late",
            str(gate),
        )
    )

    async def scenario() -> None:
        task = asyncio.create_task(execution.execute("hang", executor=executor))
        await appeared((tmp_path / "waiting").exists)
        task.cancel()
        await asyncio.sleep(0.05)
        assert not task.done()  # still waiting for evidence
        gate.touch()
        await cancelled(task)

    asyncio.run(scenario())
    assert recorded(execution.pid_dir) == []
    execution.assert_released()


@pytest.mark.parametrize("stage", [RunPhase.PREPARING, RunPhase.RELEASED])
def test_cancel_around_go(
    execution: ExecutionWorld, monkeypatch: pytest.MonkeyPatch, stage: RunPhase
) -> None:
    """``PREPARING``: before Go is sent. ``RELEASED``: as Go is sent."""
    real = execution.ledger.update

    async def scenario() -> None:
        task = asyncio.create_task(execution.execute("hang"))

        def update(record: RunRecord) -> None:
            real(record)
            if record.phase is stage:
                task.cancel()

        monkeypatch.setattr(execution.ledger, "update", update)
        await cancelled(task)
        assert nothing_running(execution)

    asyncio.run(scenario())
    if stage is RunPhase.PREPARING:
        assert recorded(execution.pid_dir) == []
    execution.assert_released()


def test_cancel_while_running(execution: ExecutionWorld) -> None:
    async def scenario() -> None:
        task = asyncio.create_task(execution.execute("child-then-hang"))
        await appeared(lambda: recorded(execution.pid_dir, "child"))
        task.cancel()
        await cancelled(task)
        assert nothing_running(execution)

    asyncio.run(scenario())
    execution.assert_released()


def test_second_cancel_during_cleanup(execution: ExecutionWorld) -> None:
    async def scenario() -> None:
        task = asyncio.create_task(execution.execute("ignore-term"))
        await appeared(lambda: recorded(execution.pid_dir))
        task.cancel()
        for _ in range(3):
            await asyncio.sleep(0.03)
            assert not task.done()
            task.cancel()
        await cancelled(task)
        assert nothing_running(execution)

    asyncio.run(scenario())
    execution.assert_released()


def test_timeout_around_a_run(execution: ExecutionWorld) -> None:
    async def scenario() -> None:
        with pytest.raises(TimeoutError):
            async with asyncio.timeout(0.5):
                await execution.execute("hang")

    asyncio.run(scenario())
    assert nothing_running(execution)
    execution.assert_released()


def test_loop_shutdown_never_releases_without_evidence(execution: ExecutionWorld) -> None:
    executor: Executor = execution.executor()
    keep: list[asyncio.Task[Execution]] = []

    async def scenario() -> None:
        keep.append(asyncio.create_task(execution.execute("hang", executor=executor)))
        await appeared(lambda: recorded(execution.pid_dir))

    asyncio.run(scenario())  # returns with the run still in flight
    if not execution.ledger.records():
        assert nothing_running(execution)
    else:
        execution.assert_held()
    assert until(lambda: nothing_running(execution))  # the supervisor saw the pipe close
