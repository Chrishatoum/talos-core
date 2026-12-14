"""How reviewed work reads to the owner, and what the owner can decide (D-039, D-048)."""

import asyncio
import json
from collections.abc import Iterator
from pathlib import Path

import pytest

from talos.council.checks import StructureChecks
from talos.council.levels import ReviewLevel
from talos.errors import ConflictError
from talos.forge.contract import EventSink, ProviderReply, ProviderRequest
from talos.memory.scheduling import SchedulingStore
from talos.memory.verification import VerificationStore
from talos.models import Purpose
from talos.nexus.review import ReviewStep, retry_task
from talos.nexus.scheduler import Wake
from talos.nexus.status import task_status
from tests.layout import Layout
from tests.memory_world import MemoryWorld, memory_world
from tests.scheduler_world import REVIEW_TABLE, build_scheduler
from tests.scheduling_world import finish_with_draft, goal_of, planned, store_plan
from tests.unit.test_review_step import at_ceiling

L = ReviewLevel


@pytest.fixture
def world(tmp_path: Path) -> Iterator[MemoryWorld]:
    with memory_world(tmp_path / "state") as built:
        yield built


def stores(world: MemoryWorld) -> tuple[SchedulingStore, VerificationStore]:
    return (
        SchedulingStore(world.database, world.content, world.clock),
        VerificationStore(world.database, world.content, world.clock),
    )


def advance(world: MemoryWorld) -> None:
    scheduling, verification = stores(world)
    ReviewStep(verification, scheduling).advance()


def status(world: MemoryWorld, task_id: str) -> str:
    return task_status(stores(world)[0].facts(task_id), lambda destination: False, None)


def answer(verdict: str, second: str = "pass") -> bytes:
    return json.dumps(
        {
            "verdict": verdict,
            "criteria": [{"id": "c1", "result": "pass"}, {"id": "c2", "result": second}],
            "corrections": "fix" if verdict == "fail" else "",
        }
    ).encode()


def the_review(world: MemoryWorld) -> str:
    rows = world.database.query(
        "SELECT task_id FROM tasks WHERE kind = 'review' ORDER BY created_at DESC LIMIT 1"
    )
    return str(rows[0][0])


def writer(world: MemoryWorld, level: ReviewLevel, **extra: object) -> str:
    return store_plan(world, planned("w", criteria=("one", "two"), level=level, **extra))["w"]  # type: ignore[arg-type]


def reviewed(world: MemoryWorld, level: ReviewLevel, reply: bytes | None, **extra: object) -> str:
    task = writer(world, level, **extra)
    finish_with_draft(world, task)
    advance(world)
    if reply is not None:
        finish_with_draft(world, the_review(world), reply, vendor="c")
        advance(world)
    return task


def test_writer_statuses_without_review(world: MemoryWorld) -> None:
    task = writer(world, L.NONE)
    assert status(world, task) == "Pending: not evaluated yet"
    finish_with_draft(world, task)
    assert status(world, task) == "Draft ready · not reviewed"
    advance(world)
    assert status(world, task) == "Draft ready · not reviewed"
    checked = writer(world, L.CHECKS)
    finish_with_draft(world, checked)
    assert status(world, checked) == "Draft ready · checking"
    advance(world)
    assert status(world, checked) == "Checks passed · not reviewed"


@pytest.mark.parametrize(
    ("level", "reply", "expected"),
    [
        (L.INDEPENDENT, None, "Under review"),
        (L.INDEPENDENT, answer("pass"), "Verified"),
        (L.INDEPENDENT_AND_OWNER, answer("pass"), "Verified · awaiting your approval"),
        (L.INDEPENDENT, answer("fail", "fail"), "Revising (round 1 of 2): not evaluated yet"),
        (L.INDEPENDENT, answer("inconclusive", "unclear"), "Review inconclusive: your decision"),
        (L.INDEPENDENT, b"garbage", "Review incomplete: your decision"),
    ],
)
def test_each_writer_status(
    world: MemoryWorld, level: ReviewLevel, reply: bytes | None, expected: str
) -> None:
    assert status(world, reviewed(world, level, reply)) == expected


def test_awaiting_reviewer_and_review_failed(world: MemoryWorld) -> None:
    task = reviewed(world, L.INDEPENDENT, None)
    scheduling, _ = stores(world)
    from talos.memory.scheduling import WaitReason

    scheduling.set_waiting(the_review(world), WaitReason.NO_DESTINATION, None)
    assert status(world, task) == "Awaiting reviewer"
    failing = writer(world, L.CHECKS, checks=StructureChecks(max_bytes=1), budget=8)
    at_ceiling(world, failing)
    finish_with_draft(world, failing, b"too long")
    advance(world)
    assert status(world, failing) == "Review failed: your decision"


@pytest.mark.parametrize(
    "reason", ["awaiting_approval", "policy_blocked", "input_too_large", "content_damaged"]
)
def test_under_review_says_why_the_review_waits(world: MemoryWorld, reason: str) -> None:
    task = reviewed(world, L.INDEPENDENT, None)
    scheduling, _ = stores(world)
    from talos.memory.scheduling import WaitReason

    destination = "fake-cloud-2" if reason == "awaiting_approval" else None
    scheduling.set_waiting(the_review(world), WaitReason(reason), destination)
    assert status(world, task) == f"Under review: {reason}"


def test_owner_retry_after_review_failed_starts_an_owner_revision(world: MemoryWorld) -> None:
    task = writer(world, L.CHECKS, checks=StructureChecks(max_bytes=1), budget=8)
    at_ceiling(world, task)
    finish_with_draft(world, task, b"too long")
    advance(world)
    scheduling, verification = stores(world)
    with pytest.raises(ConflictError):  # the budget is already at its largest
        retry_task(scheduling, verification, task)
    other = reviewed(world, L.INDEPENDENT, answer("inconclusive", "unclear"))
    retry_task(scheduling, verification, other)
    assert world.database.query(
        "SELECT state, revision_round, acceptance FROM tasks WHERE task_id = ?", (other,)
    ) == [("pending", 0, "drafting")]
    assert world.database.query(
        "SELECT started_by, round FROM revisions WHERE task_id = ?", (other,)
    ) == [("owner", None)]
    assert status(world, other) == "Pending: not evaluated yet"


def test_retrying_an_incomplete_review_reruns_only_the_review(world: MemoryWorld) -> None:
    task = reviewed(world, L.INDEPENDENT, b"garbage")
    review = the_review(world)
    scheduling, verification = stores(world)
    retry_task(scheduling, verification, review)
    advance(world)
    assert world.database.query(
        "SELECT state, attempt_budget FROM tasks WHERE task_id = ?", (review,)
    ) == [("pending", 2)]
    assert status(world, task) == "Under review"
    finish_with_draft(world, review, answer("pass"), vendor="c")
    advance(world)
    assert status(world, task) == "Verified"
    assert world.database.query("SELECT revision_round FROM tasks WHERE task_id = ?", (task,)) == [
        (0,)
    ]


def test_retry_refuses_what_the_owner_cannot_retry(world: MemoryWorld) -> None:
    scheduling, verification = stores(world)
    accepted = reviewed(world, L.INDEPENDENT, answer("pass"))
    with pytest.raises(ConflictError):
        retry_task(scheduling, verification, accepted)
    with pytest.raises(ConflictError):  # a review with a valid verdict cannot be rerun
        retry_task(scheduling, verification, the_review(world))


def test_goal_cancel_during_review_ends_writer_incomplete_without_revision(
    layout: Layout,
) -> None:
    started = asyncio.Event()

    async def hangs_on_review(request: ProviderRequest, emit: EventSink) -> object:
        if request.purpose is Purpose.REVIEW:
            started.set()
            await asyncio.Event().wait()
        return ProviderReply("synthetic draft")

    scheduled = build_scheduler(layout, table=REVIEW_TABLE, cloud_2=hangs_on_review)
    ids = store_plan(scheduled.memory, planned("w", criteria=("one",), level=L.INDEPENDENT))

    async def scenario() -> None:
        runner = asyncio.create_task(scheduled.scheduler.run_until_idle())
        await started.wait()
        scheduled.scheduler.cancel_goal(goal_of(scheduled.memory, ids["w"]))
        await runner
        scheduled.scheduler.wake(Wake.OWNER)
        await scheduled.scheduler.run_until_idle()

    asyncio.run(scenario())
    db = scheduled.memory.database
    assert db.query(
        "SELECT state, acceptance, revision_round FROM tasks WHERE task_id = ?", (ids["w"],)
    ) == [("draft_ready", "review_incomplete", 0)]
    assert db.query("SELECT state FROM tasks WHERE kind = 'review'") == [("cancelled",)]
    assert db.query("SELECT count(*) FROM revisions") == [(0,)]


def _decide(world: MemoryWorld, task: str, how: str) -> None:
    from talos.memory.approvals import ApprovalStore

    store = ApprovalStore(world.database, world.content, world.clock)
    request = store.present(task)
    if how == "reject":
        store.reject(request.request_id, request.code, "owner")
    else:
        store.approve(request.request_id, request.code, "owner", override_review=how == "override")


def _owner_edit(world: MemoryWorld, level: ReviewLevel, review: bytes | None) -> str:
    from tests.scheduling_world import owner_version

    task = writer(world, level, checks=StructureChecks(max_bytes=100))
    finish_with_draft(world, task)
    advance(world)
    if level is L.INDEPENDENT:
        finish_with_draft(world, the_review(world), answer("pass"), vendor="c")
        advance(world)
    owner_version(world, task, b"my edit")
    if review is not None:
        advance(world)
        if review:
            from tests.unit.test_review_step import review_task

            finish_with_draft(world, review_task(world), review, vendor="c")
            advance(world)
    return task


@pytest.mark.parametrize(
    ("scenario", "expected"),
    [
        ("verified_approved", "Verified · approved by you"),
        ("overridden", "Approved by you · review overridden"),
        ("checks_approved", "Approved by you · not verified"),
        ("rejected", "Rejected by you: your decision"),
        ("edit_checking", "Your edit · checking"),
        ("edit_under_review", "Your edit · under review"),
        ("edit_awaiting", "Your edit · awaiting your approval"),
    ],
)
def test_owner_decision_statuses(world: MemoryWorld, scenario: str, expected: str) -> None:
    if scenario == "verified_approved":
        task = reviewed(world, L.INDEPENDENT_AND_OWNER, answer("pass"))
        _decide(world, task, "approve")
    elif scenario == "overridden":
        task = reviewed(world, L.INDEPENDENT, answer("inconclusive", "unclear"))
        _decide(world, task, "override")
    elif scenario == "checks_approved":
        task = _owner_edit(world, L.CHECKS, b"")
        _decide(world, task, "approve")
    elif scenario == "rejected":
        task = reviewed(world, L.INDEPENDENT_AND_OWNER, answer("pass"))
        _decide(world, task, "reject")
    elif scenario == "edit_checking":
        task = _owner_edit(world, L.CHECKS, None)
    elif scenario == "edit_under_review":
        task = _owner_edit(world, L.INDEPENDENT, b"")
    else:
        task = _owner_edit(world, L.INDEPENDENT, answer("pass"))
    assert status(world, task) == expected


def test_retry_after_rejection_starts_one_owner_revision(world: MemoryWorld) -> None:
    task = reviewed(world, L.INDEPENDENT_AND_OWNER, answer("pass"))
    rejected = world.database.query(
        "SELECT execution_id FROM executions WHERE task_id = ? ORDER BY attempt DESC LIMIT 1",
        (task,),
    )[0][0]
    _decide(world, task, "reject")
    scheduling, verification = stores(world)
    retry_task(scheduling, verification, task)
    assert world.database.query(
        "SELECT state, revision_round, acceptance FROM tasks WHERE task_id = ?", (task,)
    ) == [("pending", 0, "drafting")]
    assert world.database.query(
        "SELECT started_by, round FROM revisions WHERE task_id = ?", (task,)
    ) == [("owner", None)]
    assert verification.revision_sources(task) == (
        rejected,
        None,
        world.database.query(
            "SELECT verification_id FROM verifications WHERE execution_id = ?", (rejected,)
        )[0][0],
    )


def test_retry_of_an_unrejected_awaiting_draft_is_refused(world: MemoryWorld) -> None:
    task = reviewed(world, L.INDEPENDENT_AND_OWNER, answer("pass"))
    scheduling, verification = stores(world)
    with pytest.raises(ConflictError):
        retry_task(scheduling, verification, task)
