"""Lineage: each attempt records its vendor and exact sources when it begins (D-045, D-050)."""

from pathlib import Path

import pytest

from talos.errors import StateError
from talos.forge.contract import ProviderStatus
from talos.forge.journal import AttemptOutcome, AttemptSource
from talos.memory.records import new_identifier
from talos.memory.verification import VerificationStore
from talos.models import ContentItem
from talos.sentinel.policy import Decision, ReasonCode
from tests.memory_world import START, MemoryWorld, label, memory_world


def allowed() -> Decision:
    return Decision(allowed=True, reason=ReasonCode.ALLOWED, destination_id="fake-cloud")


def draft(
    world: MemoryWorld,
    vendor: str | None,
    sources: tuple[AttemptSource, ...] = (),
    text: bytes = b"synthetic draft",
) -> str:
    _, task = world.goal_with_task()
    started = world.journal.begin(
        task.task_id, "fake-cloud", allowed, vendor=vendor, sources=sources
    )
    assert started.execution_id
    world.journal.finish(
        started.execution_id,
        AttemptOutcome(
            status=ProviderStatus.SUCCESS, output=ContentItem(label=label(), content=text)
        ),
    )
    return started.execution_id


def source(kind: str, reference: str) -> AttemptSource:
    return AttemptSource.model_validate({"kind": kind, "reference": reference})


def verified(world: MemoryWorld, execution: str, reviewer_vendor: str) -> str:
    task_id = str(
        world.database.query("SELECT task_id FROM executions WHERE execution_id = ?", (execution,))[
            0
        ][0]
    )
    verification_id = new_identifier()
    when = START.isoformat()
    with world.database.transaction():
        world.database.execute(
            "INSERT INTO verifications (verification_id, task_id, execution_id, digest, level,"
            " round, checks, review_task, verdict, reviewer_execution, reviewer_vendor,"
            " criteria_passed, criteria_failed, criteria_unclear, decided_at, created_at)"
            " VALUES (?, ?, ?, ?, 'independent', 0, 'passed', ?, 'fail', ?, ?, 0, 1, 0, ?, ?)",
            (verification_id, task_id, execution, "a" * 64, task_id, execution,
             reviewer_vendor, when, when),
        )  # fmt: skip
    return verification_id


@pytest.fixture
def world(tmp_path: Path):  # type: ignore[no-untyped-def]
    with memory_world(tmp_path / "state") as built:
        yield built


def store(world: MemoryWorld) -> VerificationStore:
    return VerificationStore(world.database, world.content, world.clock)


def test_begin_records_vendor_and_sources(world: MemoryWorld) -> None:
    upstream = draft(world, "c")
    writer = draft(world, "b", (source("input", upstream),))
    review = draft(world, "a", (source("reviewed_draft", writer), source("input", upstream)))
    assert world.database.query(
        "SELECT vendor FROM executions WHERE execution_id = ?", (writer,)
    ) == [("b",)]
    assert world.database.query(
        "SELECT position, kind, source_execution, source_verification FROM attempt_sources"
        " WHERE execution_id = ? ORDER BY position",
        (review,),
    ) == [(0, "reviewed_draft", writer, None), (1, "input", upstream, None)]


@pytest.mark.parametrize("kind", ["input", "previous_draft", "reviewed_draft", "corrections"])
def test_unknown_source_refused_before_decide(world: MemoryWorld, kind: str) -> None:
    _, task = world.goal_with_task()

    def decide() -> Decision:
        pytest.fail("decided")

    with pytest.raises(StateError):
        world.journal.begin(
            task.task_id, "fake-cloud", decide, vendor="b", sources=(source(kind, "f" * 32),)
        )
    assert world.database.query("SELECT count(*) FROM executions") == [(0,)]
    assert world.database.query("SELECT count(*) FROM decisions") == [(0,)]


def test_source_without_a_draft_is_refused(world: MemoryWorld) -> None:
    _, task = world.goal_with_task()
    started = world.journal.begin(task.task_id, "fake-cloud", allowed, vendor="b")
    assert started.execution_id
    world.journal.finish(started.execution_id, AttemptOutcome(status=ProviderStatus.TIMEOUT))
    _, other = world.goal_with_task()
    with pytest.raises(StateError):
        world.journal.begin(
            other.task_id,
            "fake-cloud",
            allowed,
            vendor="b",
            sources=(source("input", started.execution_id),),
        )


def test_contributors_include_upstream_at_any_depth(world: MemoryWorld) -> None:
    first = draft(world, "b")
    second = draft(world, "c", (source("input", first),))
    third = draft(world, "a", (source("input", second),))
    assert store(world).contributors(third) == frozenset({"a", "b", "c"})
    assert store(world).contributors(first) == frozenset({"b"})


def test_contributors_follow_attempt_not_bytes(world: MemoryWorld) -> None:
    used = draft(world, "c", text=b"same bytes")
    draft(world, "d", text=b"same bytes")  # identical draft that was never sent
    writer = draft(world, "b", (source("input", used),), text=b"same bytes")
    assert store(world).contributors(writer) == frozenset({"b", "c"})


def test_previous_draft_and_corrections_count(world: MemoryWorld) -> None:
    first = draft(world, "b")
    correction = verified(world, first, "c")
    revised = draft(
        world, "b", (source("previous_draft", first), source("corrections", correction))
    )
    assert store(world).contributors(revised) == frozenset({"b", "c"})


def test_review_sources_are_not_contributors_of_the_reviewed_draft(world: MemoryWorld) -> None:
    writer = draft(world, "b")
    draft(world, "a", (source("reviewed_draft", writer),))
    assert store(world).contributors(writer) == frozenset({"b"})


def test_null_vendor_anywhere_is_unknown(world: MemoryWorld) -> None:
    old = draft(world, None)
    newer = draft(world, "b", (source("input", old),))
    assert store(world).contributors(old) is None
    assert store(world).contributors(newer) is None
    assert store(world).contributors("f" * 32) is None


def test_dispatcher_records_the_destination_vendor(tmp_path: Path) -> None:
    import asyncio

    from tests.layout import make_layout
    from tests.scheduler_world import build_scheduler
    from tests.scheduling_world import planned, store_plan

    scheduled = build_scheduler(make_layout(tmp_path))
    store_plan(scheduled.memory, planned("a"))
    asyncio.run(scheduled.scheduler.run_until_idle())
    assert scheduled.memory.database.query("SELECT destination_id, vendor FROM executions") == [
        ("fake-cloud", "b")
    ]
