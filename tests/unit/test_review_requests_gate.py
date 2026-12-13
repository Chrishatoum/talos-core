"""Review requests (D-051, D-054, D-055): the owner approves or rejects exactly the version
presented, once, before it expires, and an override of a failed review is explicit."""

import asyncio
from collections.abc import Iterator
from pathlib import Path

import pytest

from talos.council.checks import StructureChecks
from talos.errors import ConflictError
from talos.memory.approvals import ApprovalStore, ReviewRequest
from talos.memory.scheduling import SchedulingStore
from talos.memory.verification import VerificationStore
from tests.layout import Layout
from tests.memory_world import MemoryWorld, memory_world
from tests.scheduler_world import REVIEW_TABLE, build_scheduler, reviewing
from tests.scheduling_world import finish_with_draft, planned, store_plan
from tests.unit.test_review_step import L, at_ceiling, plan, review, step, task, verdict

OWNER = "owner"


@pytest.fixture
def world(tmp_path: Path) -> Iterator[MemoryWorld]:
    with memory_world(tmp_path / "state") as built:
        yield built


def approvals(world: MemoryWorld) -> ApprovalStore:
    return ApprovalStore(world.database, world.content, world.clock)


def awaiting(world: MemoryWorld) -> dict[str, str]:
    """A writer at ``independent_and_owner`` whose review passed, and its dependent."""
    ids = plan(world, L.INDEPENDENT_AND_OWNER)
    finish_with_draft(world, ids["w"])
    step(world).advance()
    review(world, verdict())
    assert task(world, ids["w"])[1] == "awaiting_owner"
    return ids


def failed(world: MemoryWorld) -> dict[str, str]:
    ids = plan(world, L.CHECKS, checks=StructureChecks(max_bytes=1), budget=8)
    at_ceiling(world, ids["w"])
    finish_with_draft(world, ids["w"], b"too long")
    step(world).advance()
    assert task(world, ids["w"])[1] == "review_failed"
    return ids


def state_of(world: MemoryWorld, request: ReviewRequest) -> str:
    return str(
        world.database.query(
            "SELECT state FROM review_requests WHERE request_id = ?", (request.request_id,)
        )[0][0]
    )


def test_approve_accepts_the_presented_version_once(world: MemoryWorld) -> None:
    ids = awaiting(world)
    request = approvals(world).present(ids["w"])
    assert request.code == request.digest[:12]
    approvals(world).approve(request.request_id, request.code, OWNER)
    assert task(world, ids["w"])[1] == "accepted"
    assert state_of(world, request) == "approved"
    with pytest.raises(ConflictError):
        approvals(world).approve(request.request_id, request.code, OWNER)
    assert world.database.query("SELECT decided_by, override_reason FROM review_requests") == [
        (OWNER, None)
    ]


def test_wrong_code_and_wrong_owner_change_nothing(world: MemoryWorld) -> None:
    ids = awaiting(world)
    request = approvals(world).present(ids["w"])
    wrong = "0" * 12 if request.code != "0" * 12 else "1" * 12
    with pytest.raises(ConflictError):
        approvals(world).approve(request.request_id, wrong, OWNER)
    with pytest.raises(ConflictError):
        approvals(world).approve(request.request_id, request.code, "someone-else")
    assert task(world, ids["w"])[1] == "awaiting_owner"
    assert state_of(world, request) == "open"


def test_expiry_is_rechecked_inside_the_deciding_transaction(
    world: MemoryWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    ids = awaiting(world)
    request = approvals(world).present(ids["w"])
    original_open = ApprovalStore._open

    def expire_after_open(self: ApprovalStore, request_id: str) -> ReviewRequest:
        found = original_open(self, request_id)
        world.clock.advance(hours=24)
        return found

    monkeypatch.setattr(ApprovalStore, "_open", expire_after_open)
    with pytest.raises(ConflictError):
        approvals(world).approve(request.request_id, request.code, OWNER)
    assert state_of(world, request) == "expired"
    assert task(world, ids["w"])[1] == "awaiting_owner"


def test_expired_request_fails_and_is_marked_expired(world: MemoryWorld) -> None:
    ids = awaiting(world)
    request = approvals(world).present(ids["w"])
    world.clock.advance(hours=24)
    with pytest.raises(ConflictError):
        approvals(world).approve(request.request_id, request.code, OWNER)
    assert state_of(world, request) == "expired"
    assert task(world, ids["w"])[1] == "awaiting_owner"
    fresh = approvals(world).present(ids["w"])
    assert fresh.request_id != request.request_id


def test_new_version_supersedes_the_open_request(world: MemoryWorld) -> None:
    ids = plan(world, L.INDEPENDENT, budget=2)
    finish_with_draft(world, ids["w"])
    step(world).advance()
    review(world, verdict("inconclusive", "unclear"))
    request = approvals(world).present(ids["w"])
    VerificationStore(world.database, world.content, world.clock).owner_revision(ids["w"])
    assert state_of(world, request) == "superseded"
    with pytest.raises(ConflictError):
        approvals(world).approve(request.request_id, request.code, OWNER)


@pytest.mark.parametrize("how", ["cancel", "abandon"])
def test_cancel_and_abandon_supersede(world: MemoryWorld, how: str) -> None:
    ids = awaiting(world)
    request = approvals(world).present(ids["w"])
    store = SchedulingStore(world.database, world.content, world.clock)
    if how == "cancel":
        store.request_cancel(ids["w"])
    else:
        with world.database.transaction():
            world.database.execute(
                "UPDATE tasks SET acceptance = 'review_incomplete' WHERE task_id = ?", (ids["w"],)
            )
        store.abandon(ids["w"])
    assert state_of(world, request) == "superseded"
    with pytest.raises(ConflictError):
        approvals(world).approve(request.request_id, request.code, OWNER)


def test_reject_keeps_waiting_and_allows_later_approval(world: MemoryWorld) -> None:
    ids = awaiting(world)
    request = approvals(world).present(ids["w"])
    approvals(world).reject(request.request_id, request.code, OWNER)
    assert task(world, ids["w"])[1] == "awaiting_owner"
    assert approvals(world).owner_decision(ids["w"]) == "rejected"
    again = approvals(world).present(ids["w"])
    approvals(world).approve(again.request_id, again.code, OWNER)
    assert approvals(world).owner_decision(ids["w"]) == "approved"


def test_rejected_request_can_never_be_approved(world: MemoryWorld) -> None:
    ids = awaiting(world)
    request = approvals(world).present(ids["w"])
    approvals(world).reject(request.request_id, request.code, OWNER)
    with pytest.raises(ConflictError):
        approvals(world).approve(request.request_id, request.code, OWNER)
    assert task(world, ids["w"])[1] == "awaiting_owner"


def test_presenting_twice_returns_the_same_open_request(world: MemoryWorld) -> None:
    ids = awaiting(world)
    assert approvals(world).present(ids["w"]) == approvals(world).present(ids["w"])


def test_only_a_waiting_draft_is_presented(world: MemoryWorld) -> None:
    ids = plan(world, L.NONE)
    finish_with_draft(world, ids["w"])
    step(world).advance()
    with pytest.raises(ConflictError):
        approvals(world).present(ids["w"])


def test_approval_survives_reopening_the_database(tmp_path: Path) -> None:
    with memory_world(tmp_path / "state") as world:
        ids = awaiting(world)
        request = approvals(world).present(ids["w"])
    with memory_world(tmp_path / "state") as reopened:
        approvals(reopened).approve(request.request_id, request.code, OWNER)
        assert task(reopened, ids["w"])[1] == "accepted"


def test_override_is_required_and_recorded(world: MemoryWorld) -> None:
    ids = failed(world)
    request = approvals(world).present(ids["w"])
    with pytest.raises(ConflictError):
        approvals(world).approve(request.request_id, request.code, OWNER)
    assert task(world, ids["w"])[1] == "review_failed"
    approvals(world).approve(request.request_id, request.code, OWNER, override_review=True)
    assert task(world, ids["w"])[1] == "accepted"
    assert world.database.query("SELECT override_reason FROM review_requests") == [
        ("review_failed",)
    ]


def test_override_flag_on_a_passed_review_is_refused(world: MemoryWorld) -> None:
    ids = awaiting(world)
    request = approvals(world).present(ids["w"])
    with pytest.raises(ConflictError):
        approvals(world).approve(request.request_id, request.code, OWNER, override_review=True)
    assert task(world, ids["w"])[1] == "awaiting_owner"


def test_draft_approval_issues_no_grant(world: MemoryWorld) -> None:
    ids = awaiting(world)
    before = world.database.query("SELECT COUNT(*) FROM grants")
    request = approvals(world).present(ids["w"])
    approvals(world).approve(request.request_id, request.code, OWNER)
    assert world.database.query("SELECT COUNT(*) FROM grants") == before


def test_approval_releases_dependents_next_cycle(layout: Layout) -> None:
    from tests.unit.test_review_scheduling import always, answer

    sched = build_scheduler(
        layout,
        table=REVIEW_TABLE,
        cloud=reviewing(always(answer())),
        cloud_2=reviewing(always(answer())),
    )
    ids = store_plan(
        sched.memory,
        planned("w", criteria=("one", "two"), level=L.INDEPENDENT_AND_OWNER),
        planned("d", "w", inputs=("w",)),
    )
    asyncio.run(sched.scheduler.run_until_idle())
    assert sched.waiting(ids["d"]) == ("dependency_unverified", None)
    store = ApprovalStore(sched.memory.database, sched.memory.content, sched.memory.clock)
    request = store.present(ids["w"])
    store.approve(request.request_id, request.code, OWNER)
    asyncio.run(sched.scheduler.run_until_idle())
    assert sched.state(ids["d"]) == "draft_ready"


def test_waiting_for_approval_holds_no_slot(layout: Layout) -> None:
    from talos.forge.capacity import CapacityLimiter
    from tests.unit.test_review_scheduling import always, answer

    sched = build_scheduler(
        layout,
        table=REVIEW_TABLE,
        cloud=reviewing(always(answer())),
        cloud_2=reviewing(always(answer())),
        capacity=CapacityLimiter(total=1),
    )
    first = store_plan(
        sched.memory, planned("w", criteria=("one", "two"), level=L.INDEPENDENT_AND_OWNER)
    )
    asyncio.run(sched.scheduler.run_until_idle())
    assert task(sched.memory, first["w"])[1] == "awaiting_owner"
    later = store_plan(sched.memory, planned("y"))
    asyncio.run(sched.scheduler.run_until_idle())
    assert sched.state(later["y"]) == "draft_ready"
