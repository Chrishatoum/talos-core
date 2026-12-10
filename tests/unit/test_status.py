"""How a pending task reads before and after the scheduler's first pass."""

from collections.abc import Iterator
from pathlib import Path

import pytest

from talos.memory.scheduling import SchedulingStore
from talos.nexus.status import task_status
from tests.memory_world import MemoryWorld, memory_world
from tests.scheduling_world import planned, store_plan


@pytest.fixture
def world(tmp_path: Path) -> Iterator[MemoryWorld]:
    with memory_world(tmp_path / "state") as built:
        yield built


def text(store: SchedulingStore, task_id: str) -> str:
    return task_status(store.facts(task_id), lambda destination: False, None)


def test_not_evaluated_task_never_reads_ready(world: MemoryWorld) -> None:
    store = SchedulingStore(world.database, world.content, world.clock)
    ids = store_plan(world, planned("left"), planned("join", "left"))
    assert text(store, ids["left"]) == "Pending: not evaluated yet"
    assert text(store, ids["join"]) == "Pending: dependencies"
    store.mark_ready(ids["left"])
    assert text(store, ids["left"]) == "Pending: ready"
