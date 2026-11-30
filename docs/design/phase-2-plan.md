# Phase 2 Execution Engine Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Run a fake program as a provider with bounded input, output, time and concurrency, and restore capacity only on evidence that its process group is gone.

**Architecture:** The executor writes a run record, then starts a trusted supervisor. The supervisor starts a launcher in a new process group and releases it only after TALOS has saved the group id. The launcher applies limits and becomes the program. The dispatcher reserves capacity before reading or authorizing anything.

**Tech Stack:** Python 3.12+ standard library (`asyncio`, `subprocess`, `select.kqueue`, `os.pidfd_open`, `resource`, `fcntl`), Pydantic, pytest. No new dependencies.

**Spec:** [phase-2-execution-engine.md](phase-2-execution-engine.md). SAFETY.md is normative.

## Global Constraints
- Fake programs only. No application code declares a `CommandSpec` or wires a provider.
- The cleanup guarantee covers cooperative fake workers that stay in their process group.
- Capacity is restored only on confirmed cleanup. Every other path holds the destination.
- Only the supervisor signals, and only its own group while it has not collected the leader.
  The executor sends no signal to any process or group.
- No shell. No request data in arguments, environment or paths. Empty starting environment.
- No program output, instruction or context in errors, events, records, logs or representations.
- `supervisor.py`, `launcher.py`, `protocol.py`, `processes.py`, `watch.py` import only the
  standard library and each other (plus `talos.errors`).
- macOS is the tested platform. Ubuntu is unverified and recorded as such.
- Defaults: 4 runs in total, 1 per destination; output and input at most 1 MiB; `SIGTERM`,
  2 s, `SIGKILL`; confirm 5 s; drain 2 s; report 15 s; CPU 60 s, file size 16 MiB, 64 open
  files, no core dumps.
- Tests wait for observable conditions with a bound, never a fixed sleep.
- Commits are local to `phase-2`, with no assistant attribution. No push or merge.

## Review Focus
- Cancellation arriving between any two startup steps: no process survives and the slot is
  either freed with evidence or held.
- A crash leaving a half-written record: startup holds capacity or provably nothing ran.
- A program id of 0 or 1, or TALOS's own group, reaching a signal call: refused.
- A second TALOS process on the same state root: refused.
- The event loop shutting down during a run: cleanup is attempted and nothing is released
  without evidence.

Each has a test in the task that owns it (Tasks 7, 5, 1, 5, 7).

## File structure
| File (under `src/talos/` unless noted) | Responsibility |
|---|---|
| `forge/processes.py` | The only module that calls `os.killpg`; only the supervisor signals |
| `forge/watch.py` | Learn that a process exited without collecting it |
| `forge/protocol.py` | Messages between executor and supervisor |
| `forge/command.py` | `CommandSpec`, `ResourceLimits`, `Timing` |
| `forge/launcher.py` | Wait for go, apply limits, replace itself with the program |
| `forge/supervisor.py` | Own one process group from creation to evidence |
| `forge/ledger.py` | Run records, lock, release |
| `forge/capacity.py` | Slots and holds |
| `forge/pipes.py` | Asynchronous pipe ends the executor can close |
| `forge/executor.py` | One run from record to confirmation |
| `forge/subprocess_provider.py` | The `Provider` contract over the executor |
| `forge/dispatcher.py`, `contract.py`, `validation.py` | `busy` and holds |
| `__main__.py` | `runs list`, `runs release` |
| `tests/fakes/worker.py` | The one fake program |
| `tests/process_world.py` | Specs, ledger, leftover check |

Every command below runs from the repository root with `uv run --offline --locked`.

---

### Task 0: Record the approved documents

- [ ] **Step 1:** `pytest -q && ruff check . && ruff format --check .` — Expected: 440 passed, no findings.
- [ ] **Step 2:** Add only these files by name: `docs/DECISIONS.md`, `docs/PHASES.md`,
  `docs/PROGRESS.md`, `docs/PROVIDERS.md`, `docs/THREAT_MODEL.md`,
  `docs/design/phase-2-execution-engine.md` and `docs/design/phase-2-plan.md`. Leave any other
  file alone.
- [ ] **Step 3:** `git commit -m "docs: approve Phase 2 design and define the isolation gate"`

### Task 1: Process groups and exit watching

These tests check the operating system behaviour the design relies on. **If one fails for a
reason other than missing code, stop and report; do not work around it.**

**Files:** Create `forge/processes.py`, `forge/watch.py`, `tests/unit/test_processes.py`.

**Interfaces produced:**
```python
class GroupState(StrEnum):
    GONE = "gone"
    PRESENT = "present"
    UNKNOWN = "unknown"


def probe_group(pgid: int) -> GroupState: ...
def signal_group(pgid: int, signum: int) -> None: ...
def wait_until_gone(pgid: int, timeout_seconds: float) -> bool: ...


class Watcher:
    def __init__(self, pid: int, control_fd: int) -> None: ...
    def wait_exit(self, timeout_seconds: float | None) -> bool: ...
    def wait_either(self, timeout_seconds: float | None) -> tuple[bool, bool]: ...
    def close(self) -> None: ...
```
`wait_either` returns (program exited, control readable).

- [ ] **Step 1: Write failing tests**

| Test | Assertion |
|---|---|
| `test_exit_is_reported_before_the_process_is_collected` | `wait_exit(5)` is true, then `os.waitpid(pid, os.WNOHANG)[0] == pid` |
| `test_watching_an_already_exited_uncollected_process` | A watcher made after exit reports it |
| `test_running_group_is_present` | `probe_group(pid) is GroupState.PRESENT` |
| `test_collected_empty_group_is_gone` | `probe_group(pid) is GroupState.GONE` |
| `test_uncollected_leader_is_not_gone` | Before `waitpid`, the state is not `GONE` |
| `test_member_outliving_its_leader_keeps_the_group_present` | Leader collected, child alive: `PRESENT` |
| `test_permission_error_is_unknown` | Patched `os.killpg` raising `PermissionError` gives `UNKNOWN` |
| `test_dangerous_ids_are_refused` | `0`, `1`, `-5` and `os.getpgrp()` raise `ValueError` from both functions, and `os.killpg` is never called |
| `test_control_close_is_reported` | Closing the write end gives `(False, True)` |

- [ ] **Step 2:** `pytest tests/unit/test_processes.py -q` — Expected: FAIL, modules missing.
- [ ] **Step 3: Implement.** `probe_group` is `os.killpg(pgid, 0)`: `ProcessLookupError` is `GONE`, success `PRESENT`, any other `OSError` `UNKNOWN`. `signal_group` ignores `ProcessLookupError` and `PermissionError`; only the probe decides. `Watcher` uses `select.kqueue` (`NOTE_EXIT`) on macOS and `os.pidfd_open` with `select.poll` on Linux, and raises `OSError` elsewhere.
- [ ] **Step 4:** Same command — Expected: PASS.
- [ ] **Step 5:** Commit `feat: probe process groups and watch exits`

### Task 2: Command specification and protocol

**Files:** Create `forge/command.py`, `forge/protocol.py`, `tests/unit/test_command.py`, `tests/unit/test_protocol.py`; modify `errors.py` (add `ProtocolError`, `LedgerError`).

**Interfaces produced:**
```python
class ResourceLimits(StrictModel):
    cpu_seconds: int = 60
    file_size_bytes: int = 16 * 1024 * 1024
    open_files: int = 64


class Timing(StrictModel):
    term_grace_seconds: float = 2.0
    confirm_timeout_seconds: float = 5.0
    drain_timeout_seconds: float = 2.0
    report_timeout_seconds: float = 15.0


class CommandSpec(StrictModel):
    destination_id: str
    executable: str
    arguments: tuple[str, ...] = ()
    environment: tuple[tuple[str, str], ...] = Field(default=(), repr=False)
    exit_statuses: tuple[tuple[int, ProviderStatus], ...] = ()
    limits: ResourceLimits = ResourceLimits()
```
```python
class Ending(StrEnum):
    EXITED = "exited"
    SIGNALED = "signaled"
    STOPPED = "stopped"
    NOT_STARTED = "not_started"
    START_FAILED = "start_failed"


@dataclass(frozen=True)
class Start:
    executable: str
    arguments: tuple[str, ...]
    environment: tuple[tuple[str, str], ...]
    cwd: str
    cpu_seconds: int
    file_size_bytes: int
    open_files: int
    term_grace_seconds: float
    confirm_timeout_seconds: float


@dataclass(frozen=True)
class Go:
    pass


@dataclass(frozen=True)
class Prepared:
    pgid: int


@dataclass(frozen=True)
class Final:
    ending: Ending
    exit_code: int | None
    signal: int | None
    group_gone: bool


Message = Start | Go | Prepared | Final


def encode(message: Message) -> bytes: ...
def decode(line: bytes) -> Message: ...
```
One JSON object per line, at most `MAX_LINE_BYTES = 65536`.

- [ ] **Step 1: Write failing tests**

| Test | Assertion |
|---|---|
| `test_spec_refuses` (parametrized) | Relative executable; NUL in an argument or value; environment name not matching `[A-Z_][A-Z0-9_]*`; repeated name; exit code outside 1–255 or repeated; exit status `success` or `busy`; non-positive limit: each raises `ValidationError` |
| `test_spec_repr_hides_environment` | A marker value is absent from `repr(spec)` |
| `test_timing_refuses_non_positive_or_infinite` | `ValidationError` |
| `test_messages_round_trip` | `decode(encode(m)) == m` for every message type |
| `test_decode_refuses` (parametrized) | Not JSON; not an object; unknown type; missing or extra key; wrong type; boolean as integer; `pgid` below 2; `group_gone` not a boolean; line over the limit: each raises `ProtocolError` with a fixed message |
| `test_oversized_message_cannot_be_encoded` | `ProtocolError` |

- [ ] **Step 2:** `pytest tests/unit/test_command.py tests/unit/test_protocol.py -q` — Expected: FAIL.
- [ ] **Step 3: Implement** both modules. `busy` is added to `ProviderStatus` here (`BUSY = "busy"`), and `check_failure` refuses it, with `test_provider_cannot_report_busy` in `tests/unit/test_dispatch_outcomes.py` (result `malformed_response`). The existing
`test_reported_failures_keep_their_status` excludes `busy` as well as `success`.
- [ ] **Step 4:** `pytest -q` — Expected: PASS.
- [ ] **Step 5:** Commit `feat: describe approved commands and supervisor messages`

### Task 3: Launcher and fake program

**Files:** Create `forge/launcher.py`, `tests/fakes/worker.py`, `tests/unit/test_launcher.py`.

**Interfaces produced:** `python -I -S <launcher.py> <go_fd> <status_fd>`. It reads one `Start`
line from `go_fd`; end of file means exit 0 without running anything. It sets the limits,
restores default `SIGINT`, `SIGTERM`, `SIGHUP`, `SIGPIPE`, `SIGXFSZ`, changes directory,
marks `status_fd` close-on-exec and calls `os.execve`. Any failure writes one byte to
`status_fd` and exits 127. A successful start closes `status_fd` with nothing written.

`worker.py <mode>` modes (standard library only; writes its pid, and any child's, as files in
`FAKE_PID_DIR`): `reply`, `echo-input`, `exit-3`, `exit-4`, `exit-5`, `exit-9`,
`kill-self`, `hang`, `ignore-term`, `flood-output`, `flood-error`, `never-read`,
`close-output`, `bad-utf8`, `empty`, `child-then-hang`, `child-then-exit`,
`child-holds-pipe`, `escape-holding-pipe`, `escape-closed`, `report` (JSON of environment,
working directory, open descriptors, signal handlers and limits).

- [ ] **Step 1: Write failing tests**

| Test | Assertion |
|---|---|
| `test_closed_go_pipe_runs_nothing` | Exit 0; no pid file |
| `test_go_runs_the_program_with_the_same_process_id` | Pid file equals the launcher's pid |
| `test_environment_is_only_what_was_given` | Names are the given ones plus at most `LC_CTYPE` and `__CF_USER_TEXT_ENCODING` |
| `test_no_extra_descriptors` | Only 0, 1, 2 and the interpreter's directory listing descriptor |
| `test_limits_are_applied` | Reported limits equal the requested ones; core is 0 |
| `test_signals_are_default` | The five signals above are not ignored |
| `test_start_failure_is_reported` (parametrized: missing, not executable) | One status byte; exit 127; nothing on standard output |

- [ ] **Step 2:** `pytest tests/unit/test_launcher.py -q` — Expected: FAIL.
- [ ] **Step 3: Implement** both files. The launcher never writes to standard output or error. A limit already lower than requested is kept; if a limit cannot be set, fail.
- [ ] **Step 4:** Same command — Expected: PASS.
- [ ] **Step 5:** Commit `feat: add the launcher and fake program`

### Task 4: Supervisor

**Files:** Create `forge/supervisor.py`, `tests/process_world.py`, `tests/unit/test_supervisor.py`; modify
`tests/privacy/test_boundaries.py` (allow the `subprocess` import in `supervisor.py` only).

**Interfaces produced:** `python -I -m talos.forge.supervisor --control-fd N --report-fd M`.
Reads `Start`; starts the launcher with `process_group=0`; replaces its own standard streams
with `/dev/null`; sends `Prepared`; waits for `Go` or end of file. On `Go` it writes the
`Start` line to the launcher and reads the status pipe. After the program starts, it waits for its exit, end of file or `SIGTERM`; ends the group; sends `Final`; exits 0.

`tests/process_world.py` provides `fake_spec(mode, **overrides) -> CommandSpec`, the
`pid_dir` fixture and the autouse check `no_leftovers`: every recorded pid is gone within
2 s, otherwise it is killed and the test fails.

Ending the group, in this order:
1. On a stop request with the program alive: `SIGTERM`, wait up to the grace period.
2. `SIGKILL` the group while the program is still uncollected.
3. Wait up to the confirm timeout for exit. If none, report `group_gone=False`.
4. Collect the program.
5. `group_gone = wait_until_gone(pgid, confirm_timeout)`. No signal after step 4.

- [ ] **Step 1: Write failing tests** (drive the supervisor directly over pipes)

| Test | Assertion |
|---|---|
| `test_exit_is_reported_with_evidence` | `Final(EXITED, 0, None, True)`; supervisor exit 0 |
| `test_end_of_file_before_go` | `Final(NOT_STARTED, None, None, True)`; no pid file |
| `test_end_of_file_while_running_stops_the_group` | `Final.ending is STOPPED`; pid gone |
| `test_ignored_terminate_is_killed` | `signal == SIGKILL`, after at least the grace period |
| `test_children_are_removed` (parametrized over the three child modes) | `group_gone`; every pid gone; output reaches end of file |
| `test_signal_death` | `Final(SIGNALED, None, 9, True)` |
| `test_start_failure` | `START_FAILED`, `group_gone` |
| `test_terminate_to_the_supervisor_cleans_up` | Group gone; `Final` sent |
| `test_unconfirmed_when_the_probe_never_says_gone` | In process, patched probe returning `UNKNOWN`: `group_gone` false |
| `test_no_signal_after_collecting` | In process, recorded calls show every signal precedes the collect |
| `test_malformed_control_input_stops_without_running` | Exit non-zero or `NOT_STARTED`; no pid file |

- [ ] **Step 2:** `pytest tests/unit/test_supervisor.py -q` — Expected: FAIL.
- [ ] **Step 3: Implement** synchronously with `Watcher`; no `asyncio`. Report write errors (TALOS gone) are ignored after cleanup. Any unexpected exception ends the group before exiting non-zero.
- [ ] **Step 4:** Same command — Expected: PASS.
- [ ] **Step 5:** Commit `feat: supervise one process group`

### Task 5: Run ledger and capacity

**Files:** Create `forge/ledger.py`, `forge/capacity.py`, `tests/unit/test_ledger.py`, `tests/unit/test_capacity.py`.

**Interfaces produced:**
```python
class RunPhase(StrEnum):
    PREPARING = "preparing"  # go has not been sent
    RELEASED = "released"  # go may have been sent


class RunRecord(StrictModel):
    version: Literal[1] = 1
    run_id: str  # 32 lowercase hex characters
    destination_id: str
    phase: RunPhase
    created_at: datetime
    supervisor_pid: int | None = None
    worker_pgid: int | None = None


class RunLedger:
    @classmethod
    def open(cls, state_root: Path) -> "RunLedger": ...
    def close(self) -> None: ...
    @property
    def unreadable(self) -> bool: ...
    def records(self) -> tuple[RunRecord, ...]: ...
    def create(self, destination_id: str) -> RunRecord: ...
    def update(self, record: RunRecord) -> None: ...
    def workdir(self, run_id: str) -> Path: ...
    def confirm(self, run_id: str) -> None: ...
    def release(
        self, run_id: str, probe: Callable[[int], GroupState] = probe_group
    ) -> tuple[tuple[int, GroupState], ...]: ...


class Slot:
    def close(self) -> None: ...  # idempotent


class CapacityLimiter:
    def __init__(
        self, ledger: RunLedger | None = None, *, total: int = 4, per_destination: int = 1
    ) -> None: ...
    def try_reserve(self, destination_id: str) -> Slot | None: ...
    def hold(self, destination_id: str, run_id: str) -> None: ...
    def is_held(self, destination_id: str) -> bool: ...
```
Layout: `state/runs/` (lock, `<run_id>.json`, `released.log`), `state/work/<run_id>/`.
Directories `0700`, files `0600`. Writes go to `<name>.tmp`, are synced, renamed, and the
directory synced. The lock is an exclusive non-blocking `flock` held until `close`.

- [ ] **Step 1: Write failing ledger tests**

| Test | Assertion |
|---|---|
| `test_create_persists_before_returning` | A reread file equals the record; modes as above |
| `test_second_ledger_is_refused` | `LedgerError` while the first is open; succeeds after `close` |
| `test_confirm_removes_record_and_workdir` | Both gone |
| `test_confirm_does_not_follow_links` | A link in the workdir to an outside file leaves that file |
| `test_records_survive_reopening` | Same records |
| `test_bad_entry_marks_unreadable` (parametrized: bad JSON, extra key, wrong name, symlink, directory, unknown file) | `unreadable` is true |
| `test_leftover_temporary_file_is_discarded` | Temporary file without a record is removed and not unreadable; beside a record, the record remains |
| `test_release_refuses_unless_every_group_is_gone` (parametrized over supervisor and worker, `PRESENT` and `UNKNOWN`) | `LedgerError` saying the run is still held; record and workdir remain; a new limiter still holds it |
| `test_release_logs_then_removes` | Log line has run id, destination, time and probe results; record gone |
| `test_release_of_a_preparing_record_without_ids` | Succeeds with no probes |
| `test_release_refuses_a_released_record_without_group_id` | `LedgerError` |
| `test_release_refuses_a_malformed_run_id` | `../x` raises `LedgerError` |

- [ ] **Step 2: Write failing capacity tests**

| Test | Assertion |
|---|---|
| `test_per_destination_and_total_limits` | The next reservation is `None`; closing frees exactly one |
| `test_closing_twice_frees_once` | Count unchanged by the second close |
| `test_hold_keeps_the_slot_after_close` | `try_reserve` is `None`; `is_held` true |
| `test_held_destination_refuses_even_below_its_limit` | `per_destination=2`, one hold: `None` |
| `test_holds_count_against_the_total` | `total=1`, hold on A: B is `None` |
| `test_records_at_startup_are_held` | A new limiter over a reopened ledger holds them |
| `test_unreadable_ledger_holds_everything` | Every destination `None` |
| `test_limits_must_be_positive` | `ValueError` |

- [ ] **Step 3:** `pytest tests/unit/test_ledger.py tests/unit/test_capacity.py -q` — Expected: FAIL.
- [ ] **Step 4: Implement** both modules.
- [ ] **Step 5:** Same command — Expected: PASS.
- [ ] **Step 6:** Commit `feat: record runs and hold unconfirmed capacity`

### Task 6: `busy` in the dispatcher

**Files:** Modify `forge/dispatcher.py`, `tests/dispatch_world.py`; create `tests/privacy/test_dispatch_capacity.py`.

**Interfaces:** `Dispatcher(authorizer, vault, providers, clock=..., capacity: CapacityLimiter | None = None)`; `None` means a new limiter with the defaults. `DispatchResult.destination_held: bool = False`. A provider exposing a `capacity` attribute must expose this same object, else `DispatchError`.

Order: unwired → reserve → everything from Phase 1 → close the slot in `finally`.

- [ ] **Step 1: Write failing tests**

| Test | Assertion |
|---|---|
| `test_busy_reads_and_spends_nothing` | Status `busy`; vault `load` never called; grant still usable; no provider call; no decision |
| `test_busy_does_not_wait` | The second of two concurrent calls returns while the first still hangs |
| `test_slot_is_free_after` (parametrized: success, failure, error, timeout, denial, invalid request, unreadable path, caller cancellation) | The next reservation succeeds |
| `test_held_destination_is_reported` | A provider that calls `hold`: this result and the next have `destination_held`; the next is `busy` |
| `test_provider_with_another_limiter_is_refused` | `DispatchError` at construction |

- [ ] **Step 2:** `pytest tests/privacy/test_dispatch_capacity.py -q` — Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4:** `pytest -q` — Expected: PASS, including the Phase 1 concurrent grant test.
- [ ] **Step 5:** Commit `feat: refuse work as busy before reading or spending`

### Task 7: Executor

**Files:** Create `forge/pipes.py`, `forge/executor.py`, `tests/unit/test_executor.py`, `tests/unit/test_executor_cancellation.py`, `tests/privacy/test_executor_loss.py`, `tests/fakes/driver.py`, `tests/fakes/supervisors.py`; modify `tests/privacy/test_boundaries.py` (allow the `subprocess` import in `executor.py` too).

**Interfaces produced:**
```python
@dataclass(frozen=True)
class Execution:
    ending: Ending | None  # None when no valid report arrived
    exit_code: int | None
    output: bytes = field(repr=False)
    output_exceeded: bool = False
    error_bytes: int = 0
    cleanup_confirmed: bool = False


class Executor:
    def __init__(
        self,
        ledger: RunLedger,
        capacity: CapacityLimiter,
        *,
        timing: Timing = Timing(),
        supervisor_command: tuple[str, ...] = DEFAULT_SUPERVISOR_COMMAND,
    ) -> None: ...

    async def execute(
        self,
        spec: CommandSpec,
        stdin: bytes,
        max_output_bytes: int,
        on_output: Callable[[int], None],
    ) -> Execution: ...
```
One run: create the record and workdir → start the supervisor in a new session with its own
pipes → save `supervisor_pid` → send `Start` → read `Prepared` → save `worker_pgid` and
`RELEASED` → send `Go` → feed input, drain both outputs, read `Final` → confirm.

Rules:
- One invariant, in a `finally`: `confirm(run_id)` only when all five conditions in the
  design hold; otherwise `capacity.hold`. If the supervisor never started, confirm.
- Stopping means closing the control pipe. Exceeding the output limit stops the run and
  discards further output.
- No valid report (end of file, malformed, or none within the report timeout after a stop):
  close the control pipe, report unconfirmed, keep the record and hold. Send no signal, to the
  supervisor or to any group.
- The run is an inner task. A cancelled caller sets stop, waits for that task through any
  further cancellation, then re-raises.

- [ ] **Step 1: Write failing outcome tests** (`test_executor.py`)

| Test | Assertion |
|---|---|
| `test_success_confirms_and_frees` | Output matches; no record, no workdir |
| `test_input_is_delivered` | `echo-input` returns the bytes sent |
| `test_large_input_never_read` | Completes; confirmed |
| `test_output_limit` | `output_exceeded`; `output == b""`; confirmed; pid gone |
| `test_flood_of_error_output` | Completes within the test bound; `error_bytes > 1 MiB`; no error bytes retained |
| `test_output_closed_early_then_cancelled` | Cancel completes; confirmed |
| `test_missing_program` | `START_FAILED`, confirmed |
| `test_record_is_saved_before_go` | A fake program reading the record sees `released` and its own group id |
| `test_failed_save_never_runs_the_program` | `update` raising: no pid file; destination held or record confirmed |
| `test_parallel_runs` | Two `hang` runs with `per_destination=2` are alive at once |
| `test_child_holding_pipe_is_confirmed` | `child-holds-pipe` finishes, confirmed |
| `test_escape_holding_pipe_is_held` | Unconfirmed, held (the documented limit; the test kills the escapee) |
| `test_escape_with_closed_pipes_is_not_detected` | Confirmed although the escapee lives (documents the limit; the test kills it) |
| `test_repr_holds_no_output` | A marker is absent from `repr` |

- [ ] **Step 2: Write failing cancellation tests** (`test_executor_cancellation.py`)

| Test | Assertion |
|---|---|
| `test_cancel_at_each_startup_stage` (parametrized: before the supervisor exists, before `Prepared`, before `Go`, just after `Go`; delays injected by a wrapper supervisor and patched ledger calls) | `CancelledError` raised only after cleanup; no process; record removed, or held |
| `test_cancel_while_running` | Pid gone when the caller receives `CancelledError`; confirmed |
| `test_second_cancel_during_cleanup` | With `ignore-term`, cleanup still completes |
| `test_loop_shutdown_never_releases_without_evidence` | `asyncio.run` ending with a run in flight leaves either no process and no record, or a record |

- [ ] **Step 3: Write failing loss tests** (`test_executor_loss.py`)

| Test | Assertion |
|---|---|
| `test_killed_supervisor_holds_the_destination` | `cleanup_confirmed` false; record remains and destination held; patched `os.kill`, `os.killpg` and `Popen` signal methods record zero calls; the worker is still alive (the test removes it) |
| `test_executor_never_signals` (parametrized over every `supervisors.py` case) | Zero calls to the same functions |
| `test_bad_report` (parametrized with `supervisors.py`: garbage, closes early, reports gone but exits 1, reports not gone, silent after stop) | Held; record remains |
| `test_supervisor_lost_before_prepared` | No program ran; record remains; held |
| `test_unremovable_workdir_holds` | Patched removal failing: held |
| `test_killed_talos_process` | `driver.py` is `SIGKILL`ed mid-run: the worker disappears; the record remains; a new limiter holds it; `release` then succeeds |
| `test_restart_sends_no_signal` | Opening the ledger and limiter calls `os.killpg` never |

- [ ] **Step 4:** `pytest tests/unit/test_executor.py tests/unit/test_executor_cancellation.py tests/privacy/test_executor_loss.py -q` — Expected: FAIL.
- [ ] **Step 5: Implement** `pipes.py` (reader and writer over `os.pipe` with `loop.connect_read_pipe` / `connect_write_pipe`, closable at the drain timeout) and `executor.py` using `subprocess.Popen` with `env={}`, `pass_fds` and `start_new_session=True`, collected by
polling. Not `asyncio.create_subprocess_exec`: closing its transport kills a running child.
A supervisor still running after an unconfirmed run is kept referenced and collected later.
- [ ] **Step 6:** Same command — Expected: PASS.
- [ ] **Step 7:** Commit `feat: execute supervised runs`

### Task 8: Subprocess provider

**Files:** Create `forge/subprocess_provider.py`, `tests/unit/test_subprocess_provider.py`; modify `tests/contract/test_provider_contract.py`.

**Interfaces produced:**
```python
def encode_request(request: ProviderRequest) -> bytes: ...


class SubprocessProvider:
    def __init__(self, spec: CommandSpec, executor: Executor) -> None: ...
    @property
    def capacity(self) -> CapacityLimiter: ...
    async def run(self, request: ProviderRequest, emit: EventSink) -> ProviderReply: ...


def build_providers(specs: Sequence[CommandSpec], executor: Executor) -> dict[str, Provider]: ...
```
`Executor` gains a read-only `capacity` property. Input is UTF-8 JSON
`{"instruction": str, "context": [str, ...]}`, with no labels.

| Execution | Provider outcome |
|---|---|
| Cleanup unconfirmed | `provider_error`, whatever else happened |
| Output limit exceeded | `malformed_response` |
| `START_FAILED`, `NOT_STARTED` | `unavailable` |
| Exit 0, strict UTF-8 | reply; usage unknown |
| Exit 0, not UTF-8 | `malformed_response` |
| Exit code in `exit_statuses` | that status |
| Anything else | `provider_error` |

- [ ] **Step 1: Write failing tests:** one parametrized case per row; `test_input_has_no_labels`; `test_no_request_data_in_command` (the `Start` message holds no instruction or context marker); `test_output_events_carry_only_counts`; `test_duplicate_destination_is_refused`; `test_environment_marker_in_talos_is_not_inherited`; `test_markers_absent_from_records_results_and_logs`.
- [ ] **Step 2:** Make the contract factory `Callable[[Scenario, Layout], tuple[Provider, CapacityLimiter]]` with a per-factory timeout (fake: 0.05 s; subprocess: 10 s, but 0.5 s for the timeout scenario), and add `"subprocess"`. Scenario modes: `reply`, `hang`, `empty`, `exit-3`, `exit-4`, `exit-5`.
- [ ] **Step 3:** `pytest tests/unit/test_subprocess_provider.py tests/contract -q` — Expected: FAIL.
- [ ] **Step 4: Implement.**
- [ ] **Step 5:** `pytest -q` — Expected: PASS.
- [ ] **Step 6:** Commit `feat: run a fake program as a provider`

### Task 9: Release command

**Files:** Modify `__main__.py`; create `tests/unit/test_runs_command.py`.

**Interfaces:** `python -m talos runs list [--config PATH]`, `python -m talos runs release RUN_ID [--config PATH]`; the config defaults to `$TALOS_CONFIG`.

- [ ] **Step 1: Write failing tests:** `test_list_shows_records_and_probe_states` (id, destination, phase, time, states; no paths); `test_release_succeeds_when_gone` (exit 0); `test_release_refuses_when_present` (exit 1, message names the state, record remains); `test_refused_while_talos_holds_the_lock` (exit 1); `test_no_override_option` (`--force` is a usage error); `test_unreadable_entries_are_reported` (list says so; exit 1).
- [ ] **Step 2:** `pytest tests/unit/test_runs_command.py -q` — Expected: FAIL.
- [ ] **Step 3: Implement** with `load_installation(...).roots.state`.
- [ ] **Step 4:** Same command — Expected: PASS.
- [ ] **Step 5:** Commit `feat: list and release held runs`

### Task 10: Boundaries, documents and verification

**Files:** Modify `tests/privacy/test_boundaries.py`, `README.md`, `docs/ARCHITECTURE.md`, `docs/THREAT_MODEL.md`, `docs/DECISIONS.md`, `docs/PROGRESS.md`, `docs/GETTING_STARTED.md`, `forge/__init__.py`.

- [ ] **Step 1: Replace the Phase 1 source checks**, each failing first against a deliberate violation: `subprocess` imported only by `supervisor.py` and `executor.py`; no `create_subprocess` use; no `kill`, `terminate`, `send_signal` or `signal_group` use in `executor.py`; `execve` only by `launcher.py`; `os.killpg` only by `processes.py`; no `shell=` argument anywhere; no `CommandSpec(` call under `src/`; the standard-library-only modules import nothing else; only the dispatcher calls `.run(` on a provider.
- [ ] **Step 2: Documents.** THREAT_MODEL: new threats and every limitation in the design. DECISIONS: implementation choices made while building, marked awaiting review. GETTING_STARTED: the release procedure. PROGRESS: actual results and deferred issues.
- [ ] **Step 3:** In a fresh clone with an empty cache: `uv sync --locked`, then `pytest`, `ruff check .`, `ruff format --check .`, `mypy`; `pytest` on Python 3.14. Expected: all pass.
- [ ] **Step 4:** Run the process tests 20 times in a row. Expected: no failure and no leftover process (`pgrep -f tests/fakes/worker.py` prints nothing). Report any flake.
- [ ] **Step 5:** Deliberately break each cleanup condition, one at a time, and confirm a test fails: skip the group kill; accept `UNKNOWN` as gone; confirm without the final report; close the slot on cancellation; send go before saving.
- [ ] **Step 6:** Commit `docs: record Phase 2 results`. Report to the owner and stop.

## Spec coverage
| Design section | Tasks |
|---|---|
| Safe execution | 2, 3, 8 |
| Output, timeouts, cancellation | 4, 7, 8 |
| Cleanup ownership and release | 1, 4, 5, 7, 9 |
| Capacity | 5, 6 |
| Keeping real providers disabled | 10 |
| Testing and limitations | 7, 10 |
