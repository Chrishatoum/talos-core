"""How a task's state reads to the owner. Cancellation and destination cleanup are shown
separately: cleanup is tracked per destination, not per attempt (D-037, D-038)."""

from collections.abc import Callable

from talos.memory.records import TaskState
from talos.memory.scheduling import TaskFacts
from talos.nexus.readiness import readiness

_PLAIN = {
    TaskState.DRAFT_READY: "Draft ready",
    TaskState.FAILED: "Failed",
    TaskState.INTERRUPTED: "Interrupted",
    TaskState.ABANDONED: "Abandoned",
}


def task_status(facts: TaskFacts, held: Callable[[str], bool], last_destination: str | None) -> str:
    if facts.state is TaskState.PENDING:
        if facts.wait_reason is None:
            if facts.ready_since is not None:
                return "Pending: ready"  # a scheduling pass found it ready
            # Not evaluated yet: say what stored state already shows, never "ready".
            known = readiness(facts)
            return "Pending: not evaluated yet" if known is None else f"Pending: {known.value}"
        where = f" ({facts.wait_destination})" if facts.wait_destination else ""
        return f"Pending: {facts.wait_reason.value}{where}"
    if facts.state is TaskState.RUNNING:
        return "Cancelling" if facts.cancel_requested else "Running"
    if facts.state is TaskState.CANCELLED:
        if last_destination is not None and held(last_destination):
            return "Cancelled · destination held"
        return "Cancelled"
    return _PLAIN[facts.state]
