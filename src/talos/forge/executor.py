"""One run of an approved program, from its record to the evidence that it is over.

The executor sends no signal to any process or group. It stops a run by closing the control
pipe; the supervisor does the rest. Capacity is restored only when every piece of evidence
is present: a well-formed report that the group is gone, a supervisor that exited
successfully, the end of both output pipes and a removed working directory.
"""

import asyncio
import contextlib
import os
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass, field, replace

from talos.errors import DispatchError, LedgerError, ProtocolError
from talos.forge.capacity import CapacityLimiter
from talos.forge.command import CommandSpec, Timing
from talos.forge.ledger import RunLedger, RunPhase, RunRecord
from talos.forge.pipes import PipeEnd
from talos.forge.protocol import (
    MAX_LINE_BYTES,
    Ending,
    Final,
    Go,
    Message,
    Prepared,
    Start,
    decode,
    encode,
)

DEFAULT_SUPERVISOR_COMMAND = (sys.executable, "-I", "-m", "talos.forge.supervisor")
DEFAULT_TIMING = Timing()
_POLL_SECONDS = 0.01


@dataclass(frozen=True)
class Execution:
    ending: Ending | None  # None when no valid report arrived
    exit_code: int | None
    output: bytes = field(repr=False)
    output_exceeded: bool = False
    error_bytes: int = 0
    cleanup_confirmed: bool = False


_NEVER_STARTED = Execution(Ending.START_FAILED, None, b"")
_NOT_NEEDED = Execution(Ending.NOT_STARTED, None, b"")


class _Output:
    """Collects standard output up to the limit and counts standard error."""

    def __init__(self, limit: int, on_output: Callable[[int], None], stop: asyncio.Event) -> None:
        self._limit = limit
        self._on_output = on_output
        self._stop = stop
        self._chunks = bytearray()
        self.exceeded = False
        self.error_bytes = 0

    @property
    def content(self) -> bytes:
        return bytes(self._chunks)

    async def collect(self, pipe: PipeEnd) -> None:
        while chunk := await pipe.read():
            if self.exceeded:
                continue  # drain and discard
            if len(self._chunks) + len(chunk) > self._limit:
                self.exceeded = True
                self._chunks.clear()
                self._stop.set()
                continue
            self._chunks += chunk
            self._on_output(len(chunk))

    async def count_errors(self, pipe: PipeEnd) -> None:
        while chunk := await pipe.read():
            self.error_bytes += len(chunk)  # the content is discarded


class _Channel:
    """The control and report pipes of one supervisor."""

    def __init__(
        self, control: PipeEnd, report: PipeEnd, stop: asyncio.Event, timeout: float
    ) -> None:
        self._control = control
        self._report = report
        self._stop = stop
        self._timeout = timeout

    async def send(self, message: Message) -> None:
        """A supervisor that is gone or stuck shows up as a missing report."""
        with contextlib.suppress(OSError, TimeoutError):
            async with asyncio.timeout(self._timeout):
                await self._control.write(encode(message))

    async def receive(self) -> Message | None:
        """The next report, or None. A requested stop closes control and bounds the wait."""
        reading = asyncio.create_task(self._report.read_line(MAX_LINE_BYTES))
        stopping = asyncio.create_task(self._stop.wait())
        try:
            await asyncio.wait({reading, stopping}, return_when=asyncio.FIRST_COMPLETED)
            if self._stop.is_set():
                self._control.close()
                await asyncio.wait({reading}, timeout=self._timeout)
            if not reading.done():
                return None
            return decode(reading.result())
        except (OSError, ProtocolError):
            return None
        finally:
            reading.cancel()
            stopping.cancel()
            await asyncio.wait({reading, stopping})


class Executor:
    def __init__(
        self,
        ledger: RunLedger,
        capacity: CapacityLimiter,
        *,
        timing: Timing = DEFAULT_TIMING,
        supervisor_command: tuple[str, ...] = DEFAULT_SUPERVISOR_COMMAND,
    ) -> None:
        if capacity.ledger is not ledger:
            raise DispatchError("the capacity limiter must hold the runs of this ledger")
        self._ledger = ledger
        self._capacity = capacity
        self._timing = timing
        self._command = supervisor_command
        self._strays: list[subprocess.Popen[bytes]] = []

    @property
    def capacity(self) -> CapacityLimiter:
        return self._capacity

    def collect_finished(self) -> int:
        """Collect supervisors left over from unconfirmed runs; return how many remain."""
        self._strays = [process for process in self._strays if process.poll() is None]
        return len(self._strays)

    async def execute(
        self,
        spec: CommandSpec,
        stdin: bytes,
        max_output_bytes: int,
        on_output: Callable[[int], None],
    ) -> Execution:
        """Run once. A cancelled caller gets its cancellation after cleanup."""
        self.collect_finished()
        stop = asyncio.Event()
        run = asyncio.create_task(self._run(spec, stdin, max_output_bytes, on_output, stop))
        try:
            return await asyncio.shield(run)
        except asyncio.CancelledError:
            stop.set()
            while not run.done():
                with contextlib.suppress(asyncio.CancelledError):
                    await asyncio.wait({run})
            if not run.cancelled():
                run.exception()  # retrieved; the caller's cancellation takes precedence
            raise

    async def _run(
        self,
        spec: CommandSpec,
        stdin: bytes,
        limit: int,
        on_output: Callable[[int], None],
        stop: asyncio.Event,
    ) -> Execution:
        if stop.is_set():
            return replace(_NOT_NEEDED, cleanup_confirmed=True)
        record = self._ledger.create(spec.destination_id)  # on failure nothing has started
        confirmed = False
        try:
            execution, evidence = await self._supervise(
                record, spec, stdin, _Output(limit, on_output, stop), stop
            )
            if evidence:
                with contextlib.suppress(LedgerError):
                    self._ledger.confirm(record.run_id)
                    confirmed = True
        finally:
            # Every path without a confirmation holds the destination, including errors.
            if not confirmed:
                self._capacity.hold(spec.destination_id, record.run_id)
        return replace(execution, cleanup_confirmed=confirmed)

    async def _supervise(
        self,
        record: RunRecord,
        spec: CommandSpec,
        stdin: bytes,
        output: _Output,
        stop: asyncio.Event,
    ) -> tuple[Execution, bool]:
        """Return what happened and whether there is evidence that nothing is left."""
        start = Start(
            executable=spec.executable,
            arguments=spec.arguments,
            environment=spec.environment,
            cwd=str(self._ledger.workdir(record.run_id)),
            cpu_seconds=spec.limits.cpu_seconds,
            file_size_bytes=spec.limits.file_size_bytes,
            open_files=spec.limits.open_files,
            term_grace_seconds=self._timing.term_grace_seconds,
            confirm_timeout_seconds=self._timing.confirm_timeout_seconds,
        )
        try:
            encode(start)
        except ProtocolError:
            return _NEVER_STARTED, True
        try:
            process, pipes = self._spawn()
        except OSError:
            return _NEVER_STARTED, True
        control, report, stdin_pipe, stdout_pipe, stderr_pipe = pipes
        channel = _Channel(control, report, stop, self._timing.report_timeout_seconds)
        tasks: list[asyncio.Task[object]] = []
        try:
            record = record.model_copy(update={"supervisor_pid": process.pid})
            try:
                self._ledger.update(record)
            except LedgerError:
                stop.set()
            draining = {
                asyncio.create_task(output.collect(stdout_pipe)),
                asyncio.create_task(output.count_errors(stderr_pipe)),
            }
            feeding = asyncio.create_task(_feed(stdin_pipe, stdin))
            tasks += [*draining, feeding]
            await channel.send(start)
            final = await self._converse(channel, record, stop)
            if final is None:
                return Execution(None, None, b"", error_bytes=output.error_bytes), False
            exited = await _wait_for_exit(process, self._timing.report_timeout_seconds)
            done, _ = await asyncio.wait(draining, timeout=self._timing.drain_timeout_seconds)
            drained = done == draining and all(task.exception() is None for task in done)
            execution = Execution(
                final.ending,
                final.exit_code,
                output.content if drained else b"",
                output_exceeded=output.exceeded,
                error_bytes=output.error_bytes,
            )
            return execution, final.group_gone and exited == 0 and drained
        finally:
            control.close()  # first: this is what makes the supervisor clean up
            try:
                for task in tasks:
                    task.cancel()
                if tasks:
                    await asyncio.wait(tasks)
                    for task in tasks:
                        if not task.cancelled():
                            task.exception()  # retrieved
            finally:
                for pipe in pipes:
                    pipe.close()
                if process.poll() is None:
                    self._strays.append(process)  # never signalled; collected later

    async def _converse(
        self, channel: _Channel, record: RunRecord, stop: asyncio.Event
    ) -> Final | None:
        """Follow the supervisor to its final report. None if it never gives a valid one."""
        prepared = False
        while True:
            message = await channel.receive()
            if isinstance(message, Final):
                return message
            if not isinstance(message, Prepared) or prepared:
                return None
            prepared = True
            if stop.is_set():
                continue
            try:
                # Saved before go, so the program never runs with an unrecorded group.
                self._ledger.update(
                    record.model_copy(
                        update={"worker_pgid": message.pgid, "phase": RunPhase.RELEASED}
                    )
                )
            except LedgerError:
                stop.set()
                continue
            if not stop.is_set():
                await channel.send(Go())

    def _spawn(self) -> tuple["subprocess.Popen[bytes]", tuple[PipeEnd, ...]]:
        """Start the supervisor. Returns control, report, input, output and error pipes.

        An error from here means no supervisor exists, so everything that can fail is done
        before it starts.
        """
        theirs: list[int] = []
        ours: list[int] = []
        try:
            for child_reads in (True, False, True, False, False):
                read, write = os.pipe()
                theirs.append(read if child_reads else write)
                ours.append(write if child_reads else read)
            pipes = tuple(PipeEnd(descriptor) for descriptor in ours)
            control, report, stdin, stdout, stderr = theirs
            process = subprocess.Popen(  # noqa: S603 - a fixed, trusted command
                [
                    *self._command,
                    "--control-fd",
                    str(control),
                    "--report-fd",
                    str(report),
                ],
                stdin=stdin,
                stdout=stdout,
                stderr=stderr,
                pass_fds=(control, report),
                env={},
                start_new_session=True,
            )
        except BaseException:
            for descriptor in ours:
                os.close(descriptor)
            raise
        finally:
            for descriptor in theirs:
                # A supervisor may exist by now, so this must not look like a failed start.
                with contextlib.suppress(OSError):
                    os.close(descriptor)
        return process, pipes


async def _feed(pipe: PipeEnd, data: bytes) -> None:
    """A program may exit or ignore its input; that is not an error."""
    try:
        await pipe.write(data)
    finally:
        pipe.close()


async def _wait_for_exit(process: "subprocess.Popen[bytes]", timeout: float) -> int | None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while (code := process.poll()) is None and loop.time() < deadline:
        await asyncio.sleep(_POLL_SECONDS)
    return code
