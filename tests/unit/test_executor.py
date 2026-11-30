"""Single runs of the fake program through the real supervisor."""

import asyncio
import json
from pathlib import Path

import pytest

from talos.errors import LedgerError
from talos.forge.executor import Execution
from talos.forge.ledger import RunPhase, RunRecord
from talos.forge.protocol import Ending
from tests.execution_world import MIB, ExecutionWorld, appeared
from tests.process_world import alive, fake_spec, recorded, remove


def test_success_confirms_and_frees(execution: ExecutionWorld) -> None:
    result = execution.run("reply")
    assert result == Execution(Ending.EXITED, 0, b"synthetic draft", cleanup_confirmed=True)
    execution.assert_released()


@pytest.mark.parametrize("size", [0, 17, MIB])
def test_input_is_delivered(execution: ExecutionWorld, size: int) -> None:
    sent = b"x" * size
    result = execution.run("echo-input", sent)
    assert result.output == sent
    assert result.cleanup_confirmed


def test_output_progress_is_reported_as_counts(execution: ExecutionWorld) -> None:
    counts: list[int] = []
    asyncio.run(execution.execute("echo-input", b"y" * 200_000, counts=counts))
    assert sum(counts) == 200_000


def test_nonzero_exit_and_signal(execution: ExecutionWorld) -> None:
    failed = execution.run("exit-9")
    assert (failed.ending, failed.exit_code) == (Ending.EXITED, 9)
    killed = execution.run("kill-self")
    assert (killed.ending, killed.exit_code) == (Ending.SIGNALED, None)
    execution.assert_released()


def test_large_input_never_read(execution: ExecutionWorld) -> None:
    result = execution.run("never-read", b"x" * MIB)
    assert result.output == b"synthetic draft"
    assert result.cleanup_confirmed


def test_output_limit(execution: ExecutionWorld) -> None:
    result = execution.run("flood-output", limit=100_000)
    assert result.output_exceeded
    assert result.output == b""
    assert result.cleanup_confirmed
    assert not any(alive(pid) for pid in recorded(execution.pid_dir))
    execution.assert_released()


@pytest.mark.parametrize(("limit", "exceeded"), [(15, False), (14, True)])
def test_output_limit_is_exact(execution: ExecutionWorld, limit: int, exceeded: bool) -> None:
    result = execution.run("reply", limit=limit)
    assert result.output_exceeded is exceeded
    assert result.output == (b"" if exceeded else b"synthetic draft")


def test_flood_of_error_output(execution: ExecutionWorld) -> None:
    result = execution.run("flood-error")
    assert result.error_bytes > MIB
    assert result.output == b"synthetic draft"
    assert b"x" not in result.output
    assert result.cleanup_confirmed


def test_output_closed_early_then_cancelled(execution: ExecutionWorld) -> None:
    async def scenario() -> None:
        task = asyncio.create_task(execution.execute("close-output"))
        await appeared(lambda: recorded(execution.pid_dir))
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(scenario())
    execution.assert_released()


def test_missing_program(execution: ExecutionWorld) -> None:
    spec = fake_spec("reply", execution.pid_dir, executable=str(execution.pid_dir / "absent"))

    async def scenario() -> Execution:
        return await execution.executor().execute(spec, b"", MIB, lambda size: None)

    result = asyncio.run(scenario())
    assert result.ending is Ending.START_FAILED
    assert result.cleanup_confirmed
    execution.assert_released()


def test_supervisor_that_cannot_start(execution: ExecutionWorld) -> None:
    executor = execution.executor(supervisor_command=(str(execution.state / "absent"),))
    result = asyncio.run(execution.execute("reply", executor=executor))
    assert result.ending is Ending.START_FAILED
    assert result.cleanup_confirmed
    execution.assert_released()


def test_oversized_specification_starts_nothing(execution: ExecutionWorld) -> None:
    spec = fake_spec("reply", execution.pid_dir, arguments=("x" * 70_000,))

    async def scenario() -> Execution:
        return await execution.executor().execute(spec, b"", MIB, lambda size: None)

    result = asyncio.run(scenario())
    assert result.ending is Ending.START_FAILED
    execution.assert_released()


def test_record_is_saved_before_go(execution: ExecutionWorld) -> None:
    body = json.loads(execution.run("show-record").output)
    (record,) = body["records"]
    assert record["phase"] == "released"
    assert record["worker_pgid"] == body["pgid"]
    assert record["supervisor_pid"] > 1


@pytest.mark.parametrize("failing", [RunPhase.PREPARING, RunPhase.RELEASED])
def test_failed_save_never_runs_the_program(
    execution: ExecutionWorld, monkeypatch: pytest.MonkeyPatch, failing: RunPhase
) -> None:
    real = execution.ledger.update

    def update(record: RunRecord) -> None:
        if record.phase is failing:
            raise LedgerError("synthetic")
        real(record)

    monkeypatch.setattr(execution.ledger, "update", update)
    result = execution.run("reply")
    assert recorded(execution.pid_dir) == []
    assert result.ending is Ending.NOT_STARTED
    assert result.cleanup_confirmed
    execution.assert_released()


def test_parallel_runs(execution: ExecutionWorld) -> None:
    async def scenario() -> None:
        executor = execution.executor()
        tasks = [
            asyncio.create_task(execution.execute("hang", executor=executor)) for _ in range(2)
        ]
        await appeared(lambda: len(recorded(execution.pid_dir, "worker")) == 2)
        assert all(alive(pid) for pid in recorded(execution.pid_dir, "worker"))
        assert len(execution.ledger.records()) == 2
        for task in tasks:
            task.cancel()
        done = await asyncio.gather(*tasks, return_exceptions=True)
        assert all(isinstance(item, asyncio.CancelledError) for item in done)

    asyncio.run(scenario())
    execution.assert_released()


def test_child_holding_pipe_is_confirmed(execution: ExecutionWorld) -> None:
    result = execution.run("child-holds-pipe")
    assert result.output == b"synthetic draft"
    assert result.cleanup_confirmed
    execution.assert_released()


def test_escape_holding_pipe_is_held(execution: ExecutionWorld) -> None:
    """A documented limit: the escapee survives, but its open pipe is noticed."""
    result = execution.run("escape-holding-pipe")
    (escapee,) = recorded(execution.pid_dir, "escapee")
    try:
        assert not result.cleanup_confirmed
        assert alive(escapee)
        execution.assert_held()
    finally:
        remove(escapee)


def test_escape_with_closed_pipes_is_not_detected(execution: ExecutionWorld) -> None:
    """A documented limit: nothing notices an escapee that holds nothing."""
    result = execution.run("escape-closed")
    (escapee,) = recorded(execution.pid_dir, "escapee")
    try:
        assert result.cleanup_confirmed
        assert alive(escapee)
    finally:
        remove(escapee)


def test_environment_holds_only_the_specification(
    execution: ExecutionWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TALOS_SYNTHETIC_MARKER", "marker")
    body = json.loads(execution.run("report").output)
    assert "TALOS_SYNTHETIC_MARKER" not in body["environment"]
    assert body["descriptors"] == [0, 1, 2]
    assert Path(body["cwd"]).parent == execution.state / "work"


def test_repr_holds_no_output(execution: ExecutionWorld) -> None:
    result = execution.run("reply")
    assert "synthetic draft" not in repr(result)
