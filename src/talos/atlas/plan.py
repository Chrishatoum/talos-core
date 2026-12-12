"""Trusted plans: a goal and tasks with dependencies, validated before anything is stored.

Plans come only from trusted code and tests (D-031). Content fields never appear in repr or
serialization. Validation errors name the problem, never a key or any content.
"""

from enum import StrEnum
from typing import Annotated

from pydantic import Field, StringConstraints

from talos.council.checks import StructureChecks
from talos.council.criteria import MAX_CRITERIA
from talos.council.levels import ReviewLevel, effective_level
from talos.errors import PlanError
from talos.models import Classification, ContentLabel, Name, StrictModel
from talos.sentinel.registry import PolicyRegistry

MAX_TASKS = 32
MAX_INPUTS = 30
"""A dispatch holds at most 32 items: the instruction, the criteria and the inputs."""
MAX_CHECKED_INPUTS = 28
"""A checked or reviewed task may be revised or reviewed, which adds two items."""
MAX_CHECKED_BUDGET = 8
"""Each automatic revision adds one attempt, and two rounds must fit under the ceiling of 10."""

Identifier = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{32}$")]


class Role(StrEnum):
    WRITER = "writer"
    REVIEWER = "reviewer"
    RESEARCHER = "researcher"


class PlannedGoal(StrictModel):
    goal_id: Identifier
    owner_id: Name
    domain: Name
    priority: Annotated[int, Field(ge=0, le=9)]
    label: ContentLabel


class PlannedTask(StrictModel):
    key: Name
    role: Role
    label: ContentLabel
    requirements: bytes = Field(repr=False, exclude=True)
    criteria: Annotated[tuple[bytes, ...], Field(max_length=MAX_CRITERIA)] = Field(
        default=(), repr=False, exclude=True
    )
    """Acceptance criteria, one per item. They get ids ``c1..cN`` when stored (D-046)."""
    review_level: ReviewLevel | None = None
    """``None`` inherits the goal's default, then ``none`` (D-043)."""
    consequential: bool = False
    checks: StructureChecks | None = Field(default=None, repr=False, exclude=True)
    attempt_budget: Annotated[int, Field(ge=1, le=10)] = 1
    depends_on: tuple[Name, ...] = ()
    inputs: tuple[Name, ...] = ()
    """Dependencies whose drafts are sent with this task, in this order."""


class Plan(StrictModel):
    goal: PlannedGoal
    goal_text: bytes = Field(repr=False, exclude=True)
    scope: Annotated[frozenset[Name], Field(min_length=1)]
    tasks: Annotated[tuple[PlannedTask, ...], Field(min_length=1, max_length=MAX_TASKS)]
    review_default: ReviewLevel | None = None


def _check_label(label: ContentLabel, registry: PolicyRegistry, scope: frozenset[str]) -> None:
    if label.classification is Classification.SECRET:
        raise PlanError("secret content is never planned")
    if not label.domains <= registry.domains or not label.categories <= registry.categories:
        raise PlanError("a label uses an unregistered domain or category")
    if not label.domains <= scope:
        raise PlanError("a label uses a domain outside the goal's scope")


def _check_text(data: bytes) -> None:
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        raise PlanError("task and goal text must be UTF-8") from None


def validate_plan(plan: Plan, registry: PolicyRegistry) -> tuple[str, ...]:
    """Raise ``PlanError`` on the first problem; return task keys in dependency order."""
    if not plan.scope <= registry.domains:
        raise PlanError("the goal's scope uses an unregistered domain")
    _check_label(plan.goal.label, registry, plan.scope)
    _check_text(plan.goal_text)
    tasks = {}
    for task in plan.tasks:
        if not task.requirements:
            raise PlanError("a task has an empty instruction")
        _check_text(task.requirements)
        for criterion in task.criteria:
            if not criterion:
                raise PlanError("a task has an empty criterion")
            _check_text(criterion)
        level = effective_level(task.review_level, plan.review_default, task.consequential)
        reviewed = level in (ReviewLevel.INDEPENDENT, ReviewLevel.INDEPENDENT_AND_OWNER)
        if reviewed and not task.criteria:
            raise PlanError("a reviewed task needs at least one criterion")
        if level is not ReviewLevel.NONE and len(task.inputs) > MAX_CHECKED_INPUTS:
            raise PlanError("a checked or reviewed task takes more than 28 inputs")
        if level is not ReviewLevel.NONE and task.attempt_budget > MAX_CHECKED_BUDGET:
            raise PlanError("a checked or reviewed task has a budget above 8")
        if task.key in tasks:
            raise PlanError("two tasks share a key")
        tasks[task.key] = task
    for task in plan.tasks:
        if any(key not in tasks for key in task.depends_on):
            raise PlanError("a task depends on a task that is not in the plan")
        if any(key not in tasks for key in task.inputs):
            raise PlanError("a task takes input from a task that is not in the plan")
        if not set(task.inputs) <= set(task.depends_on):
            raise PlanError("a task takes input from a task it does not depend on")
        if len(set(task.depends_on)) != len(task.depends_on) or len(set(task.inputs)) != len(
            task.inputs
        ):
            raise PlanError("a task lists a dependency or input twice")
        if len(task.inputs) > MAX_INPUTS:
            raise PlanError("a task takes more than 30 inputs")
        _check_label(task.label, registry, plan.scope)
    # Kahn's algorithm with ties broken by key, so the order is stable.
    waiting = {key: set(task.depends_on) for key, task in tasks.items()}
    order: list[str] = []
    while waiting:
        ready = sorted(key for key, needs in waiting.items() if not needs)
        if not ready:
            raise PlanError("the plan has a dependency cycle")
        for key in ready:
            order.append(key)
            del waiting[key]
        for needs in waiting.values():
            needs.difference_update(ready)
    return tuple(order)
