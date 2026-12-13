"""Owner review of Phase 5: revision ordering never depends on the clock, and one malformed
check specification stops only its own task."""

from collections.abc import Iterator
from pathlib import Path

import pytest

from talos.council.checks import StructureChecks
from talos.memory.verification import VerificationStore
from tests.memory_world import MemoryWorld, memory_world
from tests.scheduling_world import finish_with_draft, planned, store_plan
from tests.unit.test_review_step import L, plan, review, step, task, verdict


@pytest.fixture
def world(tmp_path: Path) -> Iterator[MemoryWorld]:
    with memory_world(tmp_path / "state") as built:
        yield built


def verification(world: MemoryWorld) -> VerificationStore:
    return VerificationStore(world.database, world.content, world.clock)


def drafts(world: MemoryWorld, task_id: str) -> list[str]:
    return [
        str(r[0])
        for r in world.database.query(
            "SELECT execution_id FROM executions WHERE task_id = ? ORDER BY attempt", (task_id,)
        )
    ]


def test_latest_revision_is_chosen_by_attempt_not_by_clock(world: MemoryWorld) -> None:
    ids = plan(world, L.INDEPENDENT, budget=3)
    for text in (b"first draft", b"second draft"):
        finish_with_draft(world, ids["w"], text)
        step(world).advance()
        review(world, verdict("inconclusive", "unclear", "fix it"))
        assert task(world, ids["w"])[1] == "review_inconclusive"
        verification(world).owner_revision(ids["w"])
    # The clock was set back between the two revisions: the later one carries the earlier time.
    with world.database.transaction():
        world.database.execute(
            "UPDATE revisions SET started_at = '2000-01-01T00:00:00+00:00'"
            " WHERE verification_id = (SELECT v.verification_id FROM verifications v"
            "  JOIN executions e ON e.execution_id = v.execution_id"
            "  WHERE v.task_id = ? ORDER BY e.attempt DESC LIMIT 1)",
            (ids["w"],),
        )
    sources = verification(world).revision_sources(ids["w"])
    assert sources is not None
    assert sources[0] == drafts(world, ids["w"])[-1]  # the second draft, never the first
    items = verification(world).revision_items(ids["w"])
    assert world.content.read(items[0].digest) == b"second draft"


def malformed_checks(world: MemoryWorld, task_id: str) -> None:
    """An intact stored specification that no longer decodes (for example after a schema
    change): synthetic bytes, written as content and named by the task."""
    bad = b'{"format":"yaml"}'
    digest = world.content.write(bad)
    with world.database.transaction():
        world.database.execute(
            "INSERT INTO content (digest, size) VALUES (?, ?) ON CONFLICT (digest) DO NOTHING",
            (digest, len(bad)),
        )
        world.database.execute(
            "UPDATE tasks SET checks_digest = ? WHERE task_id = ?", (digest, task_id)
        )


def test_malformed_check_spec_stops_only_its_own_task(world: MemoryWorld) -> None:
    ids = store_plan(
        world,
        planned("bad", level=L.CHECKS, checks=StructureChecks(max_bytes=100)),
        planned("good", level=L.CHECKS, checks=StructureChecks(max_bytes=100)),
    )
    malformed_checks(world, ids["bad"])
    finish_with_draft(world, ids["bad"])
    finish_with_draft(world, ids["good"])
    step(world).advance()  # must not raise
    assert task(world, ids["bad"])[:3] == ("draft_ready", "review_incomplete", 0)
    assert task(world, ids["good"])[:3] == ("draft_ready", "accepted", 0)
    assert world.database.query(
        "SELECT COUNT(*) FROM verifications v JOIN tasks t ON t.task_id = v.task_id"
        " WHERE t.task_id = ?",
        (ids["bad"],),
    ) == [(0,)]
    step(world).advance()  # and stays settled on the next cycle
    assert task(world, ids["bad"])[1] == "review_incomplete"
