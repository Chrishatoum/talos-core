"""Readiness and the effective label, computed from stored facts only."""

from collections.abc import Iterator
from pathlib import Path

import pytest

from talos.forge.contract import ProviderStatus
from talos.memory.scheduling import SchedulingStore, WaitReason
from talos.models import Classification
from talos.nexus.readiness import effective_label, readiness
from tests.memory_world import MemoryWorld, label, memory_world
from tests.scheduling_world import finish_with_draft, planned, start_attempt, store_plan


@pytest.fixture
def world(tmp_path: Path) -> Iterator[MemoryWorld]:
    with memory_world(tmp_path / "state") as built:
        yield built


@pytest.fixture
def store(world: MemoryWorld) -> SchedulingStore:
    return SchedulingStore(world.database, world.content, world.clock)


def test_public_task_with_restricted_input_has_restricted_effective_label(
    world: MemoryWorld, store: SchedulingStore
) -> None:
    ids = store_plan(world, planned("a"), planned("b", "a", inputs=("a",)))
    finish_with_draft(world, ids["a"], draft_label=label(Classification.RESTRICTED))
    facts = store.facts(ids["b"])
    assert facts.label.classification is Classification.PUBLIC
    assert effective_label(facts).classification is Classification.RESTRICTED


def test_missing_input_label_counts_as_missing(world: MemoryWorld, store: SchedulingStore) -> None:
    ids = store_plan(world, planned("a"), planned("b", "a", inputs=("a",)))
    assert effective_label(store.facts(ids["b"])).classification is Classification.RESTRICTED


def test_a_dependency_without_input_does_not_raise_the_label(
    world: MemoryWorld, store: SchedulingStore
) -> None:
    ids = store_plan(world, planned("a"), planned("b", "a"))
    finish_with_draft(world, ids["a"], draft_label=label(Classification.RESTRICTED))
    assert effective_label(store.facts(ids["b"])).classification is Classification.PUBLIC


def test_each_readiness_reason(world: MemoryWorld, store: SchedulingStore) -> None:
    ids = store_plan(
        world,
        planned("a"),
        planned("b", "a", inputs=("a",)),
        planned("x"),
        planned("y", "x"),
    )
    assert readiness(store.facts(ids["a"])) is None
    assert readiness(store.facts(ids["b"])) is WaitReason.DEPENDENCIES
    finish_with_draft(world, ids["a"])
    assert readiness(store.facts(ids["b"])) is None
    finish_with_draft(world, ids["x"], status=ProviderStatus.UNAVAILABLE)
    assert readiness(store.facts(ids["y"])) is WaitReason.DEPENDENCY_UNRESOLVED
    for kept in (
        WaitReason.AWAITING_APPROVAL,
        WaitReason.POLICY_BLOCKED,
        WaitReason.INPUT_TOO_LARGE,
    ):
        destination = "fake-cloud" if kept is WaitReason.AWAITING_APPROVAL else None
        store.set_waiting(ids["b"], kept, destination)
        assert readiness(store.facts(ids["b"])) is kept
    store.set_waiting(ids["b"], WaitReason.CAPACITY, "fake-cloud")
    assert readiness(store.facts(ids["b"])) is None  # capacity is decided again each cycle


def test_interrupted_dependency_is_unresolved(world: MemoryWorld, store: SchedulingStore) -> None:
    ids = store_plan(world, planned("a"), planned("b", "a"))
    world.journal.interrupt(start_attempt(world, ids["a"]))
    assert readiness(store.facts(ids["b"])) is WaitReason.DEPENDENCY_UNRESOLVED


def test_altered_input_or_own_text_is_content_damaged(
    world: MemoryWorld, store: SchedulingStore
) -> None:
    ids = store_plan(world, planned("a"), planned("b", "a", inputs=("a",)), planned("c"))
    finish_with_draft(world, ids["a"], draft=b"draft of a")
    digest = str(world.database.query("SELECT digest FROM artifacts")[0][0])
    (world.content._directory / digest).unlink()
    assert readiness(store.facts(ids["b"])) is WaitReason.CONTENT_DAMAGED
    own = str(
        world.database.query(
            "SELECT requirements_digest FROM tasks WHERE task_id = ?", (ids["c"],)
        )[0][0]
    )
    (world.content._directory / own).write_bytes(b"altered")
    assert readiness(store.facts(ids["c"])) is WaitReason.CONTENT_DAMAGED
