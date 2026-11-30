# Phase 2 design: execution engine

Status: **approved by the owner on 2026-11-30 with changes** (isolation gate, cleanup
evidence, `busy`, and no signal from TALOS after supervisor loss), all included. SAFETY.md
stays normative. Implemented on branch `phase-2`, awaiting review.

## Intent
Run a local program as a provider and always get it back under control: bounded input,
output, time and concurrency, with its processes cleaned up on every exit path. Only fake
programs are run.

## Scope
**In:** starting approved programs, timeouts, cancellation, output limits, concurrency
limits, cleanup and evidence of it, basic resource limits.

**Out:** real provider CLIs, adapters, credentials and sign-in; operating system isolation
(the isolation gate in PHASES.md); retries, queues and scheduling (Phase 4); the database
and general task recovery (Phase 3).

**Anti-goals.** The phase has failed, even with passing tests, if a request can choose the
program or its arguments; a shell is involved; a child inherits the environment; capacity is
restored without evidence of cleanup; or program output appears in an error, event, record
or log.

## What the cleanup guarantee covers
**Cooperative fake workers that stay in their process group.** "Cleanup confirmed" means the
managed process group no longer exists. It says nothing about a process that left the group,
which needs the isolation gate.

## Approaches
| Approach | Trade-off | Outcome |
|---|---|---|
| A. TALOS starts the program in its own process group and kills the group | Smallest. If TALOS is killed outright, the program keeps running; limits need `preexec_fn`, which Python warns against | Rejected |
| B. A small trusted supervisor sits between TALOS and the program | More components. It stops the group when TALOS dies | **Approved** |
| C. Contain programs with cgroups or containers now | Strongest, but tied to Linux and the target host | Isolation gate |

## Parts (all in `forge/`)
| Part | Responsibility |
|---|---|
| Command specification | Declared by trusted code: absolute executable, fixed arguments, environment variables, exit code meanings, limits |
| Launcher | Trusted stub that becomes the program: waits for a go signal, applies limits, then replaces itself with the program |
| Supervisor | Creates the process group, releases the launcher, watches the program and TALOS, stops the group, reports whether it is gone |
| Executor | Starts the supervisor, feeds input, reads output |
| Run ledger | One small record per run under the state root |
| Capacity limiter | Global and per-destination limits |
| Subprocess provider | Implements the existing `Provider` contract |

## Safe execution
- No shell. No part of a request reaches the arguments, environment or executable path.
  Content goes only through standard input.
- The environment starts empty; only variables named in the specification are added. The
  operating system or an interpreter may add its own.
- Each run gets a new owner-only working directory under the state root. This prevents
  accidents between runs. **It is not isolation.**
- The program inherits no file descriptors beyond input, output and error.
- Limits on CPU time, created file size and open files; core dumps off. No memory or process
  count limit is claimed.

## Output, timeouts and cancellation
- Input, output and error are handled concurrently, so a full pipe cannot deadlock.
- Output is capped while it streams (1 MiB at most). Exceeding it stops the program and
  gives `malformed_response`. Partial output is never returned.
- Error output is drained, counted and discarded.
- The request deadline covers start and run. Stopping is: `SIGTERM` to the group, 2 seconds,
  then `SIGKILL`. A call may therefore end some seconds after its deadline.
- Caller cancellation, including during startup or a second cancellation during cleanup,
  completes cleanup first and then propagates.

## Cleanup ownership
| Moment | Owner | If it fails |
|---|---|---|
| Before the supervisor starts | TALOS: writes the run record first | The record stays; the destination is held |
| Startup, before the go signal | Supervisor owns the group; TALOS saves the group id **before** sending go | The launcher exits when its pipe closes, so the program never runs |
| Program running | Supervisor | It stops the group if told to, or if TALOS disappears |
| Supervisor lost, or its report is invalid or late | Nobody new. TALOS closes the control pipe and sends **no signal** | The run is unconfirmed: the record and the slot stay. A supervisor that is still alive can still end its own group |
| After a restart | Nobody signals anything: old process ids may have been reused | Every leftover record holds its destination |

**What confirms cleanup.** The supervisor kills the group while the program's process id
is still reserved (not yet collected), collects it, then probes the group until the operating
system answers "no such process". Any other answer, including "permission denied", is not
confirmation. TALOS accepts it only with all of: a well-formed final report saying the group
is gone, a supervisor that exited successfully, end of both output pipes, and a removed
working directory. Then, and only then, the record is deleted and the slot freed.

**Otherwise** the record stays, the destination accepts no work and the slot stays taken, in
this process and after any restart. An unreadable record holds every destination.

**What resumes it.** The owner stops TALOS and runs the release command for that run. It
probes every process group id in the record and refuses unless each one is gone, reporting
that the run is still held and its capacity stays reserved. A record
without a group id means go was never sent, so the program never ran. A release is logged:
the cleanup evidence before the record is removed, the completed release after it.
There is no automatic release and no override option; if an id has been reused by another
program, release waits until that group ends.

## Capacity
The dispatcher reserves a slot after finding a provider and **before** it reads content or
asks Sentinel. With no free slot, or a held destination, it returns `busy` at once: nothing
is read or spent. Defaults: 4 runs in total, 1 per destination. Held runs count against both.

## Keeping real providers disabled
The application declares no command specification and wires no provider. Only tests declare
one, running a fake script with the current Python. Source checks limit which modules may
create or signal processes and fail if application code declares a specification. These are
checks against mistakes, not enforcement.

## Platform
Developed and tested on macOS. A Linux path for watching process exit (`pidfd`) is written
but **Ubuntu is unverified**.

## Testing
One fake program with selectable behaviour:

| Area | Cases |
|---|---|
| Outcomes | success, error exit, killed by signal, missing or non-executable file, invalid text |
| Pipes | flood of output or error output, input never read, output closed early |
| Time | hang, ignored `SIGTERM`, deadline during startup |
| Cancellation | during startup, run and cleanup; repeated |
| Cleanup | child processes, a child holding a pipe open, supervisor killed, TALOS process killed |
| Capacity | parallel runs, limit reached, release on every path, held after restart, release command |
| Hygiene | environment, working directory, signals and open descriptors seen by the program |

Tests check that process ids are gone and that no test leaves a process behind. The shared
provider contract suite also runs against the subprocess provider. No new dependencies.

## Limitations
- A program that starts its own session leaves the group. If it keeps an output pipe open,
  the run is unconfirmed; if it closes them, it is **not detected**.
- If the supervisor and TALOS are both killed, programs may survive.
- After supervisor loss a program may keep running until it ends or the owner stops it.
  TALOS signals nothing, because a recorded id may have been reused.
- A crash of TALOS leaves a record even when the supervisor cleaned up, so the owner must
  release it.
- Anything running as your user can edit or delete run records.
- A program can read and write whatever your user can, and use the network.
- Resource limits are partial and differ between macOS and Linux.

## Acceptance
| PHASES.md criterion | Evidence |
|---|---|
| Parallel execution and bounded concurrency | Capacity tests |
| Failure, cancellation, timeout and cleanup | Tables above |
| No leaked capacity or orphaned processes in tests | Capacity assertions and process checks, for cooperative workers that stay in their group |
