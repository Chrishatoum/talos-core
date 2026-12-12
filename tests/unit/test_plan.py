"""Trusted plans are validated completely before anything is stored."""

from typing import Any

import pytest

from talos.atlas.plan import Plan, PlannedGoal, PlannedTask, Role, validate_plan
from talos.council.checks import StructureChecks
from talos.council.levels import ReviewLevel
from talos.errors import PlanError
from talos.models import Classification
from tests.builders import REGISTRY, label

MARKER = b"synthetic-plan-marker-41"


def goal(**overrides: Any) -> PlannedGoal:
    values: dict[str, Any] = {
        "goal_id": "a" * 32,
        "owner_id": "owner",
        "domain": "university",
        "priority": 1,
        "label": label(),
    }
    return PlannedGoal(**{**values, **overrides})


def task(key: str, **overrides: Any) -> PlannedTask:
    values: dict[str, Any] = {
        "key": key,
        "role": Role.WRITER,
        "label": label(),
        "requirements": b"synthetic requirements " + key.encode(),
        "criteria": (b"synthetic criteria",),
    }
    return PlannedTask(**{**values, **overrides})


def plan(
    *tasks: PlannedTask,
    scope: tuple[str, ...] = ("university",),
    review_default: ReviewLevel | None = None,
) -> Plan:
    return Plan(
        goal=goal(),
        goal_text=b"synthetic goal",
        scope=frozenset(scope),
        tasks=tasks,
        review_default=review_default,
    )


def test_valid_plan_orders_dependencies_first() -> None:
    order = validate_plan(
        plan(
            task("c", depends_on=("a", "b"), inputs=("b",)),
            task("b", depends_on=("a",)),
            task("a"),
        ),
        REGISTRY,
    )
    assert order == ("a", "b", "c")


def keys(n: int) -> tuple[str, ...]:
    return tuple(f"t{i}" for i in range(n))


INVALID: dict[str, Any] = {
    "duplicate": lambda: plan(task("a"), task("a")),
    "unknown_dependency": lambda: plan(task("a", depends_on=("zz",))),
    "unknown_input": lambda: plan(task("a", inputs=("zz",))),
    "input_not_dependency": lambda: plan(task("a"), task("b", depends_on=(), inputs=("a",))),
    "thirty_one_inputs": lambda: plan(
        *(task(k) for k in keys(31)),
        task("last", depends_on=keys(31), inputs=keys(31)),
    ),
    "two_cycle": lambda: plan(task("a", depends_on=("b",)), task("b", depends_on=("a",))),
    "self_cycle": lambda: plan(task("a", depends_on=("a",))),
    "secret": lambda: plan(task("a", label=label(Classification.SECRET))),
    "out_of_scope_domain": lambda: plan(task("a", label=label(domains=("career",)))),
    "unknown_category": lambda: plan(task("a", label=label(categories=("weather",)))),
    "unknown_scope_domain": lambda: plan(task("a"), scope=("university", "astrology")),
    "empty_instruction": lambda: plan(task("a", requirements=b"")),
    "requirements_not_utf8": lambda: plan(task("a", requirements=b"\xff\xfe")),
    "criteria_not_utf8": lambda: plan(task("a", criteria=(b"\xc3",))),
    "empty_criterion": lambda: plan(task("a", criteria=(b"ok", b""))),
    "review_level_without_criteria": lambda: plan(
        task("a", criteria=(), review_level=ReviewLevel.INDEPENDENT)
    ),
    "goal_review_default_without_criteria": lambda: plan(
        task("a", criteria=()), review_default=ReviewLevel.INDEPENDENT_AND_OWNER
    ),
    "consequential_without_criteria": lambda: plan(task("a", criteria=(), consequential=True)),
    "twenty_nine_inputs_with_checks": lambda: plan(
        *(task(k) for k in keys(29)),
        task("last", depends_on=keys(29), inputs=keys(29), review_level=ReviewLevel.CHECKS),
    ),
    "goal_text_not_utf8": lambda: Plan(
        goal=goal(), goal_text=b"\xff", scope=frozenset({"university"}), tasks=(task("a"),)
    ),
    "secret_goal": lambda: Plan(
        goal=goal(label=label(Classification.SECRET)),
        goal_text=b"g",
        scope=frozenset({"university"}),
        tasks=(task("a"),),
    ),
}


@pytest.mark.parametrize("case", sorted(INVALID))
def test_invalid_plan_is_refused(case: str) -> None:
    with pytest.raises(PlanError):
        validate_plan(INVALID[case](), REGISTRY)


def test_thirty_three_tasks_are_refused_by_the_model() -> None:
    with pytest.raises(ValueError):
        plan(*(task(k) for k in keys(33)))


def test_thirty_inputs_are_accepted() -> None:
    validate_plan(
        plan(*(task(k) for k in keys(30)), task("last", depends_on=keys(30), inputs=keys(30))),
        REGISTRY,
    )


def test_plan_repr_has_no_content() -> None:
    built = Plan(
        goal=goal(),
        goal_text=MARKER,
        scope=frozenset({"university"}),
        tasks=(
            task(
                "a",
                requirements=MARKER,
                criteria=(MARKER,),
                checks=StructureChecks(headings=("# " + MARKER.decode(),)),
            ),
        ),
    )
    text = repr(built) + str(built) + built.model_dump_json()
    assert MARKER.decode() not in text


def test_errors_carry_no_keys_or_content() -> None:
    with pytest.raises(PlanError) as caught:
        validate_plan(plan(task("secretive-key", depends_on=("zz-missing",))), REGISTRY)
    assert "secretive-key" not in str(caught.value)
    assert "zz-missing" not in str(caught.value)


def test_twenty_eight_inputs_with_review_and_thirty_without_are_accepted() -> None:
    validate_plan(
        plan(
            *(task(k) for k in keys(28)),
            task(
                "last", depends_on=keys(28), inputs=keys(28), review_level=ReviewLevel.INDEPENDENT
            ),
        ),
        REGISTRY,
    )
    validate_plan(
        plan(
            *(task(k) for k in keys(30)),
            task("last", depends_on=keys(30), inputs=keys(30), review_level=ReviewLevel.NONE),
        ),
        REGISTRY,
    )


def test_fifty_one_criteria_are_refused_by_the_model() -> None:
    with pytest.raises(ValueError):
        task("a", criteria=tuple(b"c" for _ in range(51)))


def test_checked_task_budget_leaves_room_for_both_rounds() -> None:
    # The ceiling is 10 attempts and each revision adds one: 8 is the most that still fits two.
    validate_plan(plan(task("w", attempt_budget=8, review_level=ReviewLevel.CHECKS)), REGISTRY)
    validate_plan(plan(task("w", attempt_budget=10)), REGISTRY)
    with pytest.raises(PlanError):
        validate_plan(plan(task("w", attempt_budget=9, review_level=ReviewLevel.CHECKS)), REGISTRY)
    with pytest.raises(PlanError):
        validate_plan(
            plan(task("w", attempt_budget=9), review_default=ReviewLevel.INDEPENDENT), REGISTRY
        )
