"""Helpers for scheduling tests: synthetic plans stored in a temporary database."""

from collections.abc import Sequence

from talos.atlas.plan import Plan, PlannedGoal, PlannedTask, Role
from talos.council.checks import StructureChecks
from talos.council.levels import ReviewLevel
from talos.forge.contract import ProviderStatus
from talos.forge.journal import AttemptOutcome, AttemptSource
from talos.memory.plans import PlanStore
from talos.memory.records import label_from
from talos.models import Classification, ContentItem, ContentLabel
from talos.sentinel.policy import Decision, ReasonCode
from tests.builders import REGISTRY, label
from tests.memory_world import MemoryWorld, new_id


def planned(
    key: str,
    *deps: str,
    inputs: Sequence[str] = (),
    task_label: ContentLabel | None = None,
    role: Role = Role.WRITER,
    budget: int = 1,
    criteria: Sequence[str] | None = None,
    level: ReviewLevel | None = None,
    checks: StructureChecks | None = None,
    consequential: bool = False,
) -> PlannedTask:
    return PlannedTask(
        key=key,
        role=role,
        label=task_label or label(Classification.PUBLIC),
        requirements=f"synthetic requirements {key}".encode(),
        criteria=tuple(
            c.encode()
            for c in (criteria if criteria is not None else (f"synthetic criterion {key}",))
        ),
        review_level=level,
        checks=checks,
        consequential=consequential,
        depends_on=deps,
        inputs=tuple(inputs),
        attempt_budget=budget,
    )


def store_plan(
    world: MemoryWorld,
    *tasks: PlannedTask,
    priority: int = 1,
    review_default: ReviewLevel | None = None,
) -> dict[str, str]:
    plan = Plan(
        goal=PlannedGoal(
            goal_id=new_id(),
            owner_id="owner",
            domain="university",
            priority=priority,
            label=label(Classification.PUBLIC),
        ),
        goal_text=b"synthetic goal",
        scope=frozenset({"university"}),
        tasks=tasks,
        review_default=review_default,
    )
    return PlanStore(world.database, world.records).store(plan, REGISTRY)


def goal_of(world: MemoryWorld, task_id: str) -> str:
    return str(
        world.database.query("SELECT goal_id FROM tasks WHERE task_id = ?", (task_id,))[0][0]
    )


def finish_with_draft(
    world: MemoryWorld,
    task_id: str,
    draft: bytes = b"synthetic draft",
    draft_label: ContentLabel | None = None,
    status: ProviderStatus = ProviderStatus.SUCCESS,
    vendor: str | None = "a",
    sources: tuple[AttemptSource, ...] = (),
) -> str:
    """Run one attempt of ``task_id`` through the journal, as the dispatcher would."""
    decision = Decision(allowed=True, reason=ReasonCode.ALLOWED, destination_id="fake-local")
    started = world.journal.begin(
        task_id, "fake-local", lambda: decision, vendor=vendor, sources=sources
    )
    assert started.execution_id is not None
    output = None
    if status is ProviderStatus.SUCCESS:
        output = ContentItem(label=draft_label or label(Classification.PUBLIC), content=draft)
    world.journal.finish(started.execution_id, AttemptOutcome(status=status, output=output))
    return started.execution_id


def start_attempt(world: MemoryWorld, task_id: str) -> str:
    decision = Decision(allowed=True, reason=ReasonCode.ALLOWED, destination_id="fake-local")
    started = world.journal.begin(task_id, "fake-local", lambda: decision)
    assert started.execution_id is not None
    return started.execution_id


def owner_version(world: MemoryWorld, task_id: str, data: bytes) -> str:
    """Record ``data`` as an owner version of ``task_id``, edited from its current version,
    through the store the import uses (D-052), with the base version's label."""
    from talos.memory.approvals import ApprovalStore

    base, level, domains, categories = world.database.query(
        "SELECT e.execution_id, a.classification, a.domains, a.categories"
        " FROM executions e JOIN artifacts a ON a.execution_id = e.execution_id"
        " WHERE e.task_id = ? AND e.status = 'success' ORDER BY e.attempt DESC LIMIT 1",
        (task_id,),
    )[0]
    store = ApprovalStore(world.database, world.content, world.clock)
    return store.record_owner_version(
        task_id, str(base), data, label_from(level, domains, categories)
    )
