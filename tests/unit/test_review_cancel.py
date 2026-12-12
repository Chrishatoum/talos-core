"""After the owner cancels a writer or its goal, nothing automatic sends its draft anywhere:
no review is opened and no revision is started (final review, Critical 1)."""

from collections.abc import Iterator
from pathlib import Path

import pytest

from talos.council.checks import StructureChecks
from talos.council.levels import ReviewLevel
from talos.errors import ConflictError
from talos.memory.scheduling import SchedulingStore
from tests.memory_world import MemoryWorld, memory_world
from tests.scheduling_world import finish_with_draft, goal_of
from tests.unit.test_review_step import L, plan, review_task, step, task, verdict


@pytest.fixture
def world(tmp_path: Path) -> Iterator[MemoryWorld]:
    with memory_world(tmp_path / "state") as built:
        yield built


def store(world: MemoryWorld) -> SchedulingStore:
    return SchedulingStore(world.database, world.content, world.clock)


def counts(world: MemoryWorld) -> tuple[object, ...]:
    return world.database.query(
        "SELECT (SELECT COUNT(*) FROM revisions),"
        " (SELECT COUNT(*) FROM tasks WHERE kind = 'review')"
    )[0]


def test_goal_cancelled_before_failed_checks_starts_no_revision(world: MemoryWorld) -> None:
    ids = plan(world, L.CHECKS, checks=StructureChecks(headings=("# Summary",)), budget=2)
    finish_with_draft(world, ids["w"], b"no heading")
    store(world).cancel_goal(goal_of(world, ids["w"]))
    step(world).advance()
    assert task(world, ids["w"])[:3] == ("draft_ready", "review_incomplete", 0)
    assert counts(world) == (0, 0)
    assert store(world).pending() == ()


def test_goal_cancelled_before_review_opens_no_review(world: MemoryWorld) -> None:
    ids = plan(world, ReviewLevel.INDEPENDENT)
    finish_with_draft(world, ids["w"])
    store(world).cancel_goal(goal_of(world, ids["w"]))
    step(world).advance()
    assert task(world, ids["w"])[:3] == ("draft_ready", "review_incomplete", 0)
    assert counts(world) == (0, 0)


def test_goal_cancelled_after_failing_verdict_committed_starts_no_revision(
    world: MemoryWorld,
) -> None:
    ids = plan(world, L.INDEPENDENT, budget=2)
    finish_with_draft(world, ids["w"])
    step(world).advance()
    finish_with_draft(world, review_task(world), verdict("fail", "fail", "fix"), vendor="c")
    store(world).cancel_goal(goal_of(world, ids["w"]))
    step(world).advance()
    assert task(world, ids["w"])[:3] == ("draft_ready", "review_incomplete", 0)
    assert counts(world) == (0, 1)
    # The verdict itself is still recorded, once.
    assert world.database.query("SELECT verdict FROM verifications WHERE verdict IS NOT NULL") == [
        ("fail",)
    ]


def test_writer_cancelled_after_its_draft_starts_no_revision(world: MemoryWorld) -> None:
    ids = plan(world, L.CHECKS, checks=StructureChecks(headings=("# Summary",)), budget=2)
    finish_with_draft(world, ids["w"], b"no heading")
    store(world).request_cancel(ids["w"])
    step(world).advance()
    assert task(world, ids["w"])[:3] == ("draft_ready", "review_incomplete", 0)
    assert counts(world) == (0, 0)
    assert store(world).facts(ids["w"]).cancel_requested
    assert store(world).pending() == ()


@pytest.mark.parametrize("outcome", ["review_failed", "review_incomplete", "review_inconclusive"])
def test_owner_can_abandon_a_draft_waiting_for_their_decision(
    world: MemoryWorld, outcome: str
) -> None:
    ids = plan(world, L.INDEPENDENT)
    finish_with_draft(world, ids["w"])
    step(world).advance()
    if outcome == "review_failed":
        finish_with_draft(world, review_task(world), verdict("fail", "fail"), vendor="c")
        with world.database.transaction():
            world.database.execute(
                "UPDATE tasks SET revision_round = 2 WHERE task_id = ?", (ids["w"],)
            )
    elif outcome == "review_inconclusive":
        finish_with_draft(world, review_task(world), verdict("inconclusive", "unclear"), vendor="c")
    else:
        finish_with_draft(world, review_task(world), b"not json", vendor="c")
    step(world).advance()
    assert task(world, ids["w"])[1] == outcome
    outcome_of = store(world).abandon(ids["w"])
    assert task(world, ids["w"])[0] == "abandoned"
    assert outcome_of.cancelled == (ids["d"],)


def test_abandon_refuses_an_accepted_or_reviewing_draft(world: MemoryWorld) -> None:
    ids = plan(world, L.INDEPENDENT)
    finish_with_draft(world, ids["w"])
    step(world).advance()
    with pytest.raises(ConflictError):
        store(world).abandon(ids["w"])
