"""Owner versions (D-052): reviewed at the task's level, always waiting for the owner, never
revised automatically, never spending the attempt budget."""

from collections.abc import Iterator
from pathlib import Path

import pytest

from talos.council.checks import StructureChecks
from talos.memory.scheduling import SchedulingStore
from talos.memory.verification import VerificationStore
from tests.memory_world import MemoryWorld, memory_world
from tests.scheduling_world import finish_with_draft, owner_version, planned, store_plan
from tests.unit.test_review_step import L, plan, review, step, task, verdict


@pytest.fixture
def world(tmp_path: Path) -> Iterator[MemoryWorld]:
    with memory_world(tmp_path / "state") as built:
        yield built


def revisions(world: MemoryWorld) -> int:
    return int(str(world.database.query("SELECT COUNT(*) FROM revisions")[0][0]))


def test_owner_version_at_level_none_waits_for_owner(world: MemoryWorld) -> None:
    ids = plan(world, L.NONE)
    finish_with_draft(world, ids["w"])
    step(world).advance()
    assert task(world, ids["w"])[1] == "accepted"
    owner_version(world, ids["w"], b"my edit")
    step(world).advance()
    assert task(world, ids["w"])[:2] == ("draft_ready", "awaiting_owner")


def test_owner_version_failing_checks_ends_review_failed_without_revision(
    world: MemoryWorld,
) -> None:
    ids = plan(world, L.CHECKS, checks=StructureChecks(max_bytes=20), budget=3)
    finish_with_draft(world, ids["w"], b"short")
    step(world).advance()
    owner_version(world, ids["w"], b"an edit far longer than twenty bytes")
    step(world).advance()
    assert task(world, ids["w"])[:3] == ("draft_ready", "review_failed", 0)
    assert revisions(world) == 0


def test_owner_version_passing_checks_waits_for_owner(world: MemoryWorld) -> None:
    ids = plan(world, L.CHECKS, checks=StructureChecks(max_bytes=20))
    finish_with_draft(world, ids["w"], b"short")
    step(world).advance()
    owner_version(world, ids["w"], b"my short edit")
    step(world).advance()
    assert task(world, ids["w"])[:2] == ("draft_ready", "awaiting_owner")


def test_owner_version_failing_verdict_ends_review_failed_without_revision(
    world: MemoryWorld,
) -> None:
    ids = plan(world, L.INDEPENDENT, budget=3)
    finish_with_draft(world, ids["w"])
    step(world).advance()
    review(world, verdict())
    assert task(world, ids["w"])[1] == "accepted"
    owner_version(world, ids["w"], b"my edit")
    step(world).advance()
    review(world, verdict("fail", "fail", "no"))
    assert task(world, ids["w"])[:3] == ("draft_ready", "review_failed", 0)
    assert revisions(world) == 0


def test_owner_version_passing_review_waits_for_owner(world: MemoryWorld) -> None:
    ids = plan(world, L.INDEPENDENT)
    finish_with_draft(world, ids["w"])
    step(world).advance()
    review(world, verdict())
    owner_version(world, ids["w"], b"my edit")
    step(world).advance()
    review(world, verdict())
    assert task(world, ids["w"])[:2] == ("draft_ready", "awaiting_owner")


def test_owner_attempt_does_not_use_the_budget(world: MemoryWorld) -> None:
    ids = store_plan(world, planned("w", level=L.CHECKS, checks=StructureChecks(max_bytes=5)))
    finish_with_draft(world, ids["w"], b"too long for five")
    owner_version(world, ids["w"], b"also too long")
    step(world).advance()
    assert task(world, ids["w"])[:2] == ("draft_ready", "review_failed")
    verification = VerificationStore(world.database, world.content, world.clock)
    verification.owner_revision(ids["w"])  # budget 1 -> 2; one provider attempt used
    finish_with_draft(world, ids["w"], b"ok")  # dispatches: the owner attempt is not counted


def test_owner_version_lineage_keeps_the_writer_vendor(world: MemoryWorld) -> None:
    ids = plan(world, L.NONE)
    finish_with_draft(world, ids["w"], vendor="b")
    edit = owner_version(world, ids["w"], b"my edit")
    verification = VerificationStore(world.database, world.content, world.clock)
    assert verification.contributors(edit) == frozenset({"b", "owner"})


def test_last_destination_ignores_owner_versions(world: MemoryWorld) -> None:
    ids = plan(world, L.NONE)
    finish_with_draft(world, ids["w"])
    owner_version(world, ids["w"], b"my edit")
    store = SchedulingStore(world.database, world.content, world.clock)
    assert store.last_destination(ids["w"]) == "fake-local"
