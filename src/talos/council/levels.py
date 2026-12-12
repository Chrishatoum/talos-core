"""Review levels, chosen by the owner's plan only (D-039, D-043)."""

from enum import StrEnum


class ReviewLevel(StrEnum):
    NONE = "none"
    CHECKS = "checks"
    INDEPENDENT = "independent"
    INDEPENDENT_AND_OWNER = "independent_and_owner"


def effective_level(
    task: ReviewLevel | None, goal: ReviewLevel | None, consequential: bool
) -> ReviewLevel:
    """The task's own level, else the goal's, else ``none``. Consequential work always gets
    an independent review followed by the owner's approval."""
    if consequential:
        return ReviewLevel.INDEPENDENT_AND_OWNER
    if task is not None:
        return task
    return goal if goal is not None else ReviewLevel.NONE
