"""Readiness and the effective label, from stored facts only. Pure functions."""

from talos.memory.records import TaskState
from talos.memory.scheduling import TaskFacts, WaitReason
from talos.models import ContentLabel, derive_label

_UNRESOLVED = frozenset(
    {TaskState.FAILED, TaskState.INTERRUPTED, TaskState.CANCELLED, TaskState.ABANDONED}
)
_KEPT = frozenset(
    {WaitReason.AWAITING_APPROVAL, WaitReason.POLICY_BLOCKED, WaitReason.INPUT_TOO_LARGE}
)
"""Reasons only a grant change or an owner decision clears, never readiness itself."""


def effective_label(facts: TaskFacts) -> ContentLabel:
    """The label derived from every item a dispatch would carry: the instruction and the
    criteria under the task label, and each input draft under its stored label. An input
    with no draft counts as unclassified, which is enforced as restricted."""
    labels = [facts.label, facts.label]
    for draft in facts.inputs:
        labels.append(
            draft.label
            if draft.label is not None
            else ContentLabel(
                classification=None,
                domains=facts.label.domains,
                categories=facts.label.categories,
            )
        )
    return derive_label(labels)


def readiness(facts: TaskFacts) -> WaitReason | None:
    """Why a pending task cannot start, or ``None`` when it is ready."""
    states = dict(facts.dependencies)
    damaged_input = any(
        states.get(draft.task_id) is TaskState.DRAFT_READY
        and (draft.digest is None or not draft.intact)
        for draft in facts.inputs
    )
    if not facts.own_content_intact or damaged_input:
        return WaitReason.CONTENT_DAMAGED
    if any(state in _UNRESOLVED for state in states.values()):
        return WaitReason.DEPENDENCY_UNRESOLVED
    if facts.kind == "work" and facts.unverified:
        return WaitReason.DEPENDENCY_UNVERIFIED  # dependents start only on accepted drafts
    if any(state is not TaskState.DRAFT_READY for state in states.values()):
        return WaitReason.DEPENDENCIES
    if facts.wait_reason in _KEPT:
        return facts.wait_reason
    return None
