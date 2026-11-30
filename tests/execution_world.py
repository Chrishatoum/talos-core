"""An executor over real processes running only the fake program."""

import asyncio
import contextlib
import os
import subprocess
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from talos.forge.capacity import CapacityLimiter
from talos.forge.command import Timing
from talos.forge.executor import DEFAULT_SUPERVISOR_COMMAND, Execution, Executor
from talos.forge.ledger import RunLedger
from tests.builders import CLOUD
from tests.process_world import fake_spec, until

DESTINATION = CLOUD.destination_id
FAST = Timing(
    term_grace_seconds=0.3,
    confirm_timeout_seconds=5.0,
    drain_timeout_seconds=0.5,
    report_timeout_seconds=10.0,
)
MIB = 1024 * 1024


@dataclass
class ExecutionWorld:
    state: Path
    pid_dir: Path
    ledger: RunLedger
    capacity: CapacityLimiter
    executors: list[Executor] = field(default_factory=list)

    def executor(
        self,
        *,
        timing: Timing = FAST,
        supervisor_command: tuple[str, ...] = DEFAULT_SUPERVISOR_COMMAND,
    ) -> Executor:
        value = Executor(
            self.ledger, self.capacity, timing=timing, supervisor_command=supervisor_command
        )
        self.executors.append(value)
        return value

    async def execute(
        self,
        mode: str,
        stdin: bytes = b"",
        *,
        limit: int = MIB,
        executor: Executor | None = None,
        counts: list[int] | None = None,
    ) -> Execution:
        environment = (
            ("FAKE_PID_DIR", str(self.pid_dir)),
            ("FAKE_RUNS", str(self.state / "runs")),
        )
        spec = fake_spec(mode, self.pid_dir, environment=environment)
        record = counts.append if counts is not None else lambda size: None
        return await (executor or self.executor()).execute(spec, stdin, limit, record)

    def run(self, mode: str, stdin: bytes = b"", *, limit: int = MIB) -> Execution:
        async def bounded() -> Execution:
            return await asyncio.wait_for(self.execute(mode, stdin, limit=limit), 30)

        return asyncio.run(bounded())

    def assert_released(self) -> None:
        """Confirmed cleanup: no record, no working directory, nothing held."""
        assert self.ledger.records() == ()
        assert list((self.state / "work").iterdir()) == []
        assert not self.capacity.is_held(DESTINATION)

    def assert_held(self) -> None:
        assert len(self.ledger.records()) == 1
        assert self.capacity.is_held(DESTINATION)
        assert self.capacity.try_reserve(DESTINATION) is None


@pytest.fixture
def execution(tmp_path: Path, pid_dir: Path) -> Iterator[ExecutionWorld]:
    state = tmp_path.resolve() / "execution-state"  # beside any layout
    state.mkdir(mode=0o700)
    ledger = RunLedger.open(state)
    world = ExecutionWorld(state, pid_dir, ledger, CapacityLimiter(ledger))
    yield world
    collected = until(lambda: not any(e.collect_finished() for e in world.executors))
    ledger.close()
    assert collected, "a supervisor is still running"


async def appeared(condition: object, timeout: float = 10.0) -> None:
    """Wait on the event loop for something observable, with a bound."""
    assert callable(condition)
    deadline = asyncio.get_running_loop().time() + timeout
    while not condition():
        assert asyncio.get_running_loop().time() < deadline, "condition never became true"
        await asyncio.sleep(0.01)


@contextlib.contextmanager
def recording_signals() -> Iterator[list[str]]:
    """Record, and do not deliver, every signal this process tries to send."""
    calls: list[str] = []
    patch = pytest.MonkeyPatch()
    patch.setattr(os, "kill", lambda *args: calls.append("kill"))
    patch.setattr(os, "killpg", lambda *args: calls.append("killpg"))
    for method in ("kill", "terminate", "send_signal"):
        patch.setattr(
            subprocess.Popen, method, lambda *args, name=method: calls.append(f"Popen.{name}")
        )
    try:
        yield calls
    finally:
        patch.undo()
