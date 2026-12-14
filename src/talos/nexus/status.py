"""How a task's state reads to the owner. Cancellation and destination cleanup are shown
separately: cleanup is tracked per destination, not per attempt (D-037, D-038). A writer's draft
reads as exactly what was checked, and never as verified unless an independent review of that
version passed (D-039)."""

from collections.abc import Callable

from talos.council.levels import ReviewLevel
from talos.memory.records import TaskState
from talos.memory.scheduling import TaskFacts, WaitReason
from talos.nexus.readiness import readiness

_DECIDED = {
    "awaiting_owner": "Verified · awaiting your approval",
    "review_failed": "Review failed: your decision",
    "review_inconclusive": "Review inconclusive: your decision",
    "review_incomplete": "Review incomplete: your decision",
}
_ACCEPTED = {
    ReviewLevel.NONE: "Draft ready · not reviewed",
    ReviewLevel.CHECKS: "Checks passed · not reviewed",
}
_PLAIN = {
    TaskState.DRAFT_READY: "Draft ready",
    TaskState.FAILED: "Failed",
    TaskState.INTERRUPTED: "Interrupted",
    TaskState.ABANDONED: "Abandoned",
}


def task_status(facts: TaskFacts, held: Callable[[str], bool], last_destination: str | None) -> str:
    if facts.kind == "work" and facts.revision_round > 0:
        prefix = f"Revising (round {facts.revision_round} of 2)"
        if facts.state is TaskState.PENDING:
            return f"{prefix}: {_pending(facts).removeprefix('Pending: ')}"
        if facts.state is TaskState.RUNNING and not facts.cancel_requested:
            return prefix
    if facts.state is TaskState.DRAFT_READY and facts.kind == "work":
        return _draft(facts)
    if facts.state is TaskState.PENDING:
        return _pending(facts)
    if facts.state is TaskState.RUNNING:
        return "Cancelling" if facts.cancel_requested else "Running"
    if facts.state is TaskState.CANCELLED:
        if last_destination is not None and held(last_destination):
            return "Cancelled · destination held"
        return "Cancelled"
    return _PLAIN[facts.state]


def _pending(facts: TaskFacts) -> str:
    if facts.wait_reason is None:
        if facts.ready_since is not None:
            return "Pending: ready"  # a scheduling pass found it ready
        # Not evaluated yet: say what stored state already shows, never "ready".
        known = readiness(facts)
        return "Pending: not evaluated yet" if known is None else f"Pending: {known.value}"
    where = f" ({facts.wait_destination})" if facts.wait_destination else ""
    return f"Pending: {facts.wait_reason.value}{where}"


_BLOCKED = frozenset(
    {
        WaitReason.AWAITING_APPROVAL,
        WaitReason.POLICY_BLOCKED,
        WaitReason.INPUT_TOO_LARGE,
        WaitReason.CONTENT_DAMAGED,
    }
)
"""Waits of a review task that only the owner can end; the writer's status names them."""


def _draft(facts: TaskFacts) -> str:
    if facts.acceptance == "accepted" and facts.owner_decision in ("approved", "overridden"):
        return _approved(facts)
    if facts.level is ReviewLevel.NONE and not facts.owner_version:
        return _ACCEPTED[ReviewLevel.NONE]  # accepted at once (D-043)
    if facts.acceptance == "accepted":
        return _ACCEPTED.get(facts.level, "Verified")
    if facts.acceptance in _DECIDED:
        if facts.owner_decision == "rejected":
            return "Rejected by you: your decision"
        if facts.owner_version and facts.acceptance == "awaiting_owner":
            return "Your edit · awaiting your approval"
        return _DECIDED[facts.acceptance]
    if facts.acceptance == "under_review":
        text = "Under review"
        if facts.reviewer_waiting is WaitReason.NO_DESTINATION:
            text = "Awaiting reviewer"
        elif facts.reviewer_waiting in _BLOCKED:
            text = f"Under review: {facts.reviewer_waiting.value}"  # needs the owner to unblock
    else:
        text = "Draft ready · checking"
    if facts.owner_version:
        return "Your edit · " + text.removeprefix("Draft ready · ").lower()
    return text


def _approved(facts: TaskFacts) -> str:
    """An owner approval never makes a draft verified: only an independent review of that
    exact version does, and an override never does (F2)."""
    if facts.owner_decision == "overridden":
        return "Approved by you · review overridden"
    if facts.verified:
        return "Verified · approved by you"
    return "Approved by you · not verified"
