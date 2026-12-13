"""Synthetic session and weekly reports through the real scheduler."""

import asyncio
from datetime import datetime, timedelta

import pytest

from talos.forge.capacity import CapacityLimiter
from talos.models import Classification
from talos.nexus.quota import Allowance, Budget, QuotaPolicy, QuotaReport
from talos.nexus.router import RoutingTable, route
from tests.builders import CLOUD, CLOUD_2, REGISTRY, label
from tests.layout import Layout
from tests.scheduler_world import ALL_ROLES, build_scheduler
from tests.scheduling_world import planned, store_plan
from tests.unit.test_router import NOW, facts, paused

A, B = CLOUD.destination_id, CLOUD_2.destination_id
POLICY = QuotaPolicy(Allowance(10, 5), {"writer": Allowance(4, 2)})
TABLE = RoutingTable({A: ALL_ROLES, B: ALL_ROLES}, (A, B), {A: POLICY, B: POLICY})


def report(now: datetime, session: int, weekly: int, minutes: int = 60) -> QuotaReport:
    return QuotaReport(
        Allowance(session, weekly), now, now + timedelta(minutes=minutes), now + timedelta(days=2)
    )


@pytest.mark.parametrize(("session", "weekly"), [(13, 90), (90, 6)])
def test_wait_for_fresh_allowance(layout: Layout, session: int, weekly: int) -> None:
    world = build_scheduler(layout, table=TABLE)
    ids = store_plan(world.memory, planned("a"))
    clock = world.memory.clock
    world.scheduler.report_quota(A, report(clock(), session, weekly))
    world.scheduler.report_quota(B, report(clock(), 100, 100, 1))
    clock.advance(minutes=1)
    asyncio.run(world.scheduler.run_until_idle())
    assert world.waiting(ids["a"]) == ("no_destination", None)
    assert not world.executions()
    world.scheduler.report_quota(A, report(clock(), 14, 7))
    asyncio.run(world.scheduler.run_until_idle())
    assert len(world.cloud.calls) == 1


def test_parallel_tasks_cannot_spend_same_allowance(layout: Layout) -> None:
    world = build_scheduler(layout, table=TABLE, capacity=CapacityLimiter(per_destination=2))
    store_plan(world.memory, planned("a"), planned("b"))
    snapshot = report(world.memory.clock(), 14, 7)
    world.scheduler.report_quota(A, snapshot)
    asyncio.run(world.scheduler.run_until_idle())
    world.scheduler.report_quota(A, snapshot)
    asyncio.run(world.scheduler.run_until_idle())
    assert len(world.cloud.calls) == 1
    assert not world.cloud_2.calls


@pytest.mark.parametrize(
    ("session", "weekly", "minutes", "winner"),
    [
        (90, 90, 60, B),
        (90, 10, 60, A),
        (20, 90, 60, A),
        (50, 50, 30, B),
        (50, 50, 60, A),
    ],
)
def test_limiting_window_then_reset_then_preference(
    layout: Layout, session: int, weekly: int, minutes: int, winner: str
) -> None:
    world = build_scheduler(layout, table=TABLE)
    store_plan(world.memory, planned("a"))
    now = world.memory.clock()
    world.scheduler.report_quota(A, report(now, 50, 50))
    world.scheduler.report_quota(B, report(now, session, weekly, minutes))
    asyncio.run(world.scheduler.run_until_idle())
    assert [row[1] for row in world.executions()] == [winner]


def test_use_free_slot_before_higher_quota(layout: Layout) -> None:
    world = build_scheduler(layout, table=TABLE)
    store_plan(world.memory, planned("a"))
    slot = world.capacity.try_reserve(A)
    assert slot
    world.scheduler.report_quota(A, report(world.memory.clock(), 99, 99))
    world.scheduler.report_quota(B, report(world.memory.clock(), 40, 40))
    asyncio.run(world.scheduler.run_until_idle())
    slot.close()
    assert len(world.cloud_2.calls) == 1


def test_quota_cannot_override_policy_vendor_or_pause() -> None:
    budgets = {A: Budget(report(NOW, 100, 100))}
    public = label(Classification.PUBLIC)
    restricted = label(Classification.RESTRICTED)
    assert (
        route(facts(), restricted, REGISTRY, TABLE, {}, NOW, budgets=budgets).destination_id is None
    )
    assert (
        route(
            facts(), public, REGISTRY, TABLE, {}, NOW, frozenset({CLOUD.vendor}), budgets=budgets
        ).destination_id
        is None
    )
    assert (
        route(facts(), public, REGISTRY, TABLE, {A: paused(A)}, NOW, budgets=budgets).reason
        != "chosen"
    )


def test_invalid_or_stale_usage_is_never_available() -> None:
    with pytest.raises(ValueError):
        report(NOW, 101, 50)
    budget = Budget(report(NOW, 100, 100))
    assert budget.score(POLICY, "writer", NOW + POLICY.max_age) is None
    assert budget.score(POLICY, "reviewer", NOW) is None


def test_refund_when_disclosure_denied(layout: Layout) -> None:
    world = build_scheduler(layout, table=TABLE)
    ids = store_plan(world.memory, planned("a", task_label=label(Classification.INTERNAL)))
    world.scheduler.report_quota(A, report(world.memory.clock(), 14, 7))
    asyncio.run(world.scheduler.run_until_idle())
    assert world.waiting(ids["a"]) == ("awaiting_approval", A)
    store_plan(world.memory, planned("b"))
    asyncio.run(world.scheduler.run_until_idle())
    assert len(world.cloud.calls) == 1


def test_delayed_snapshot_cannot_restore_a_completed_charge(layout: Layout) -> None:
    world = build_scheduler(layout, table=TABLE)
    store_plan(world.memory, planned("a"), planned("b"))
    clock = world.memory.clock
    world.scheduler.report_quota(A, report(clock(), 14, 7))
    clock.advance(seconds=1)
    delayed = report(clock(), 14, 7)
    clock.advance(seconds=1)
    asyncio.run(world.scheduler.run_until_idle())
    world.scheduler.report_quota(A, delayed)
    asyncio.run(world.scheduler.run_until_idle())
    assert len(world.cloud.calls) == 1
    clock.advance(seconds=1)
    world.scheduler.report_quota(A, report(clock(), 14, 7))
    asyncio.run(world.scheduler.run_until_idle())
    assert len(world.cloud.calls) == 2
