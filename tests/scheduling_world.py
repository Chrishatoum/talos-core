"""Helpers for scheduling tests: synthetic plans stored in a temporary database."""

from collections.abc import Sequence

from talos.atlas.plan import Plan, PlannedGoal, PlannedTask, Role
from talos.council.checks import StructureChecks
from talos.council.levels import ReviewLevel
from talos.forge.contract import ProviderStatus
from talos.forge.journal import AttemptOutcome, AttemptSource
from talos.memory.plans import PlanStore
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
    """Record ``data`` as an owner version of ``task_id``, edited from its current version.

    A stand-in for the real import (Phase 6, Task 8): content, an owner attempt with the next
    attempt number, its artifact (the base version's label) and a ``previous_draft`` source;
    earlier verifications invalidated and the task back to ``drafting``.
    """
    db = world.database
    base = db.query(
        "SELECT e.execution_id, e.attempt, a.classification, a.domains, a.categories"
        " FROM executions e JOIN artifacts a ON a.execution_id = e.execution_id"
        " WHERE e.task_id = ? AND e.status = 'success' ORDER BY e.attempt DESC LIMIT 1",
        (task_id,),
    )[0]
    attempt = (
        int(
            str(db.query("SELECT max(attempt) FROM executions WHERE task_id = ?", (task_id,))[0][0])
        )
        + 1
    )
    execution_id = new_id()
    digest = world.content.write(data)
    now = world.clock().isoformat()
    with db.transaction():
        db.execute(
            "INSERT INTO content (digest, size) VALUES (?, ?)"
            " ON CONFLICT (digest) DO UPDATE SET removed_at = NULL",
            (digest, len(data)),
        )
        db.execute(
            "INSERT INTO executions (execution_id, task_id, attempt, destination_id,"
            " decision_id, state, status, dropped_events, started_at, ended_at, vendor, origin)"
            " VALUES (?, ?, ?, 'owner', NULL, 'finished', 'success', 0, ?, ?, 'owner', 'owner')",
            (execution_id, task_id, attempt, now, now),
        )
        db.execute(
            "INSERT INTO artifacts (execution_id, digest, classification, domains, categories,"
            " created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (execution_id, digest, base[2], base[3], base[4], now),
        )
        db.execute(
            "INSERT INTO attempt_sources (execution_id, position, kind, source_execution)"
            " VALUES (?, 0, 'previous_draft', ?)",
            (execution_id, base[0]),
        )
        db.execute(
            "UPDATE verifications SET invalidated_at = ? WHERE task_id = ?"
            " AND invalidated_at IS NULL",
            (now, task_id),
        )
        db.execute("UPDATE tasks SET acceptance = 'drafting' WHERE task_id = ?", (task_id,))
    return execution_id
