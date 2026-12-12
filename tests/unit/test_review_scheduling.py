"""Review tasks through the scheduler: routed away from every contributor, gated dependents,
revisions (D-041, D-045, D-047). Vendors: b = fake-cloud, c = fake-cloud-2, a = fake-local."""

import asyncio
import json
from collections.abc import Callable
from datetime import datetime

from talos.atlas.plan import Role
from talos.council.levels import ReviewLevel
from talos.forge.contract import ProviderRequest
from talos.memory.records import TaskState
from talos.memory.scheduling import TaskFacts
from talos.models import Classification, Purpose
from talos.nexus.router import RoutingTable, route
from talos.nexus.scheduler import Wake
from tests.builders import CLOUD, CLOUD_2, LOCAL, REGISTRY, standing
from tests.layout import Layout
from tests.memory_world import label
from tests.scheduler_world import (
    ALL_ROLES,
    REVIEW_TABLE,
    SchedulerWorld,
    build_scheduler,
    reviewing,
)
from tests.scheduling_world import planned, store_plan

L = ReviewLevel


def answer(verdict: str = "pass", second: str = "pass", corrections: str = "") -> bytes:
    return json.dumps(
        {
            "verdict": verdict,
            "criteria": [{"id": "c1", "result": "pass"}, {"id": "c2", "result": second}],
            "corrections": corrections,
        }
    ).encode()


def always(reply: bytes) -> Callable[[ProviderRequest], bytes]:
    return lambda request: reply


def world_with(layout: Layout, **behaviours: object) -> SchedulerWorld:
    return build_scheduler(layout, table=REVIEW_TABLE, **behaviours)  # type: ignore[arg-type]


def reviews(provider: object) -> int:
    calls: list[ProviderRequest] = provider.calls  # type: ignore[attr-defined]
    return len([r for r in calls if r.purpose is Purpose.REVIEW])


def run(world: SchedulerWorld) -> None:
    asyncio.run(world.scheduler.run_until_idle())


def review_rows(world: SchedulerWorld) -> list[tuple[object, ...]]:
    return world.memory.database.query(
        "SELECT r.state, r.wait_reason, e.destination_id FROM tasks r"
        " LEFT JOIN executions e ON e.task_id = r.task_id WHERE r.kind = 'review'"
        " ORDER BY r.created_at"
    )


def acceptance(world: SchedulerWorld, task_id: str) -> str:
    return str(
        world.memory.database.query("SELECT acceptance FROM tasks WHERE task_id = ?", (task_id,))[
            0
        ][0]
    )


def two_criteria(key: str, *deps: str, **extra: object):  # type: ignore[no-untyped-def]
    return planned(key, *deps, criteria=("one", "two"), **extra)  # type: ignore[arg-type]


def test_review_routing_excludes_writer_vendor(layout: Layout) -> None:
    world = world_with(
        layout, cloud=reviewing(always(answer())), cloud_2=reviewing(always(answer()))
    )
    ids = store_plan(world.memory, two_criteria("w", level=L.INDEPENDENT))
    run(world)
    assert review_rows(world) == [("draft_ready", None, CLOUD_2.destination_id)]
    assert reviews(world.cloud) == 0
    assert acceptance(world, ids["w"]) == "accepted"


def test_review_routing_excludes_upstream_vendor(layout: Layout) -> None:
    def upstream_on_cloud_2(request: ProviderRequest) -> bytes:
        return answer()

    table = RoutingTable(
        capabilities={
            CLOUD.destination_id: ALL_ROLES,
            CLOUD_2.destination_id: frozenset({Role.RESEARCHER, Role.REVIEWER}),
            LOCAL.destination_id: frozenset({Role.REVIEWER}),
        },
        preference=(CLOUD_2.destination_id, CLOUD.destination_id, LOCAL.destination_id),
    )
    world = build_scheduler(
        layout,
        table=table,
        cloud=reviewing(always(answer())),
        cloud_2=reviewing(upstream_on_cloud_2),
        local=reviewing(always(answer())),
    )
    ids = store_plan(
        world.memory,
        planned("u", role=Role.RESEARCHER),
        two_criteria("w", "u", inputs=("u",), level=L.INDEPENDENT),
    )
    run(world)
    # u on c (cloud-2), w on b (cloud); the review must go to a (local), never b or c.
    assert reviews(world.cloud_2) == 0 and reviews(world.cloud) == 0
    assert review_rows(world) == [("draft_ready", None, LOCAL.destination_id)]
    assert acceptance(world, ids["w"]) == "accepted"


def test_no_eligible_reviewer_waits_and_never_self_verifies(layout: Layout) -> None:
    table = RoutingTable(
        capabilities={CLOUD.destination_id: ALL_ROLES}, preference=(CLOUD.destination_id,)
    )
    world = build_scheduler(layout, table=table, cloud=reviewing(always(answer())))
    ids = store_plan(world.memory, two_criteria("w", level=L.INDEPENDENT))
    run(world)
    assert review_rows(world) == [("pending", "no_destination", None)]
    assert reviews(world.cloud) == 0
    assert acceptance(world, ids["w"]) == "under_review"


def test_reviewer_of_corrections_is_excluded_for_the_revision(layout: Layout) -> None:
    world = world_with(
        layout,
        cloud=reviewing(always(answer())),
        cloud_2=reviewing(always(answer("fail", "fail", "fix c2"))),
        local=reviewing(always(answer())),
    )
    ids = store_plan(world.memory, two_criteria("w", level=L.INDEPENDENT, budget=1))
    run(world)
    # Round 1: written on b, failed by c. Round 2: b and c contributed, so only a may review.
    assert [r[2] for r in review_rows(world)] == [CLOUD_2.destination_id, LOCAL.destination_id]
    assert reviews(world.cloud_2) == 1
    assert acceptance(world, ids["w"]) == "accepted"


def test_two_vendors_only_second_round_waits_for_a_third(layout: Layout) -> None:
    table = RoutingTable(
        capabilities={CLOUD.destination_id: ALL_ROLES, CLOUD_2.destination_id: ALL_ROLES},
        preference=(CLOUD.destination_id, CLOUD_2.destination_id),
    )
    world = build_scheduler(
        layout,
        table=table,
        cloud=reviewing(always(answer())),
        cloud_2=reviewing(always(answer("fail", "fail", "fix"))),
    )
    ids = store_plan(world.memory, two_criteria("w", level=L.INDEPENDENT))
    run(world)
    assert review_rows(world)[-1] == ("pending", "no_destination", None)
    assert acceptance(world, ids["w"]) == "under_review"


def test_unknown_lineage_routes_nowhere() -> None:
    facts = TaskFacts(
        task_id="a" * 32,
        goal_id="b" * 32,
        role="reviewer",
        label=label(),
        state=TaskState.PENDING,
        priority=1,
        scope=frozenset({"university"}),
        created_at=datetime(2030, 1, 1).astimezone(),
        ready_since=None,
        wait_reason=None,
        wait_destination=None,
        cancel_requested=False,
        own_content_intact=True,
        dependencies=(),
        inputs=(),
    )
    now = datetime(2030, 1, 1).astimezone()
    chosen = route(facts, label(), REGISTRY, REVIEW_TABLE, {}, now, excluded_vendors=None)
    assert (chosen.destination_id, chosen.reason) == (None, "no_destination")
    every = route(
        facts, label(), REGISTRY, REVIEW_TABLE, {}, now, excluded_vendors=frozenset({"a", "b", "c"})
    )
    assert every.reason == "no_destination"


def test_reviewer_needs_review_purpose_grant(layout: Layout) -> None:
    internal = label(Classification.INTERNAL)
    world = world_with(
        layout, cloud=reviewing(always(answer())), cloud_2=reviewing(always(answer()))
    )
    world.memory.grants.add(standing(grant_id="w1"))  # execution on fake-cloud only
    world.memory.grants.add(standing(grant_id="w2", destination_id=CLOUD_2.destination_id))
    ids = store_plan(world.memory, two_criteria("w", level=L.INDEPENDENT, task_label=internal))
    run(world)
    assert review_rows(world) == [("pending", "awaiting_approval", None)]
    assert reviews(world.cloud_2) == 0
    world.memory.grants.add(
        standing(grant_id="r1", purpose=Purpose.REVIEW, destination_id=CLOUD_2.destination_id)
    )
    world.scheduler.wake(Wake.GRANTS)
    run(world)
    assert reviews(world.cloud_2) == 1
    assert acceptance(world, ids["w"]) == "accepted"


def test_restricted_draft_reviewed_only_locally(layout: Layout) -> None:
    restricted = label(Classification.RESTRICTED)
    world = world_with(
        layout,
        cloud=reviewing(always(answer())),
        cloud_2=reviewing(always(answer())),
        local=reviewing(always(answer())),
    )
    ids = store_plan(world.memory, two_criteria("w", level=L.INDEPENDENT, task_label=restricted))
    run(world)
    # Written locally (a); the only local reviewer is the writer's vendor, so nobody reviews.
    assert reviews(world.cloud) == reviews(world.cloud_2) == reviews(world.local) == 0
    assert review_rows(world) == [("pending", "no_destination", None)]
    assert acceptance(world, ids["w"]) == "under_review"


def test_dependents_wait_unverified_until_accepted_and_never_under_owner_level(
    layout: Layout,
) -> None:
    world = world_with(
        layout, cloud=reviewing(always(answer())), cloud_2=reviewing(always(answer()))
    )
    ids = store_plan(
        world.memory,
        two_criteria("w", level=L.INDEPENDENT_AND_OWNER),
        planned("d", "w", inputs=("w",)),
    )
    run(world)
    assert acceptance(world, ids["w"]) == "awaiting_owner"
    assert world.waiting(ids["d"]) == ("dependency_unverified", None)
    assert world.state(ids["d"]) == "pending"


def test_full_run_fail_revise_pass(layout: Layout) -> None:
    replies = iter([answer("fail", "fail", "fix two"), answer()])

    def reviewer(request: ProviderRequest) -> bytes:
        return next(replies)

    drafts = iter([b"first draft", b"second draft", b"dependent draft"])

    async def writer(request: ProviderRequest, emit: object) -> object:
        from talos.forge.contract import ProviderReply

        return ProviderReply(next(drafts).decode())

    world = world_with(
        layout,
        cloud=writer,
        cloud_2=reviewing(reviewer),
        local=reviewing(reviewer),
    )
    ids = store_plan(
        world.memory,
        two_criteria("w", level=L.INDEPENDENT),
        planned("d", "w", inputs=("w",)),
    )
    run(world)
    assert acceptance(world, ids["w"]) == "accepted"
    assert world.state(ids["d"]) == "draft_ready"
    dependent = [r for r in world.cloud.calls if r.instruction.content.endswith(b" d")]
    assert [item.content for item in dependent[0].context][1:] == [b"second draft"]
    assert world.memory.database.query(
        "SELECT revision_round FROM tasks WHERE task_id = ?", (ids["w"],)
    ) == [(1,)]


def test_review_attempt_records_reviewed_draft_and_input_sources(layout: Layout) -> None:
    world = world_with(
        layout, cloud=reviewing(always(answer())), cloud_2=reviewing(always(answer()))
    )
    ids = store_plan(
        world.memory,
        planned("u"),
        two_criteria("w", "u", inputs=("u",), level=L.INDEPENDENT),
    )
    run(world)
    db = world.memory.database

    def execution_of(task_id: str) -> str:
        return str(
            db.query("SELECT execution_id FROM executions WHERE task_id = ?", (task_id,))[0][0]
        )

    review = str(db.query("SELECT task_id FROM tasks WHERE kind = 'review'")[0][0])
    assert db.query(
        "SELECT kind, source_execution FROM attempt_sources WHERE execution_id = ?"
        " ORDER BY position",
        (execution_of(review),),
    ) == [("reviewed_draft", execution_of(ids["w"])), ("input", execution_of(ids["u"]))]
