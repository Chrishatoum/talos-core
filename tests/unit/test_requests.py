"""A dispatch is built only from stored task text and the declared input drafts."""

from collections.abc import Iterator
from pathlib import Path

import pytest

from talos.council.criteria import encode_criteria
from talos.forge.dispatcher import DispatchRequest
from talos.memory.scheduling import SchedulingStore, WaitReason
from talos.memory.verification import VerificationStore
from talos.models import Classification, Purpose
from talos.nexus.requests import build_request
from tests.memory_world import MemoryWorld, label, memory_world
from tests.scheduling_world import finish_with_draft, planned, store_plan


@pytest.fixture
def world(tmp_path: Path) -> Iterator[MemoryWorld]:
    with memory_world(tmp_path / "state") as built:
        yield built


@pytest.fixture
def store(world: MemoryWorld) -> SchedulingStore:
    return SchedulingStore(world.database, world.content, world.clock)


def build(world: MemoryWorld, store: SchedulingStore, task_id: str) -> DispatchRequest | WaitReason:
    verification = VerificationStore(world.database, world.content, world.clock)
    return build_request(store.facts(task_id), "fake-local", store, world.records, verification)


def test_request_holds_only_stored_text_with_stored_labels(
    world: MemoryWorld, store: SchedulingStore
) -> None:
    ids = store_plan(world, planned("a"), planned("b", "a", inputs=("a",)))
    finish_with_draft(world, ids["a"], b"marker-draft-7", label(Classification.CONFIDENTIAL))
    request = build(world, store, ids["b"])
    assert isinstance(request, DispatchRequest)
    assert request.task_id == ids["b"]
    assert request.destination_id == "fake-local"
    assert request.purpose is Purpose.EXECUTION
    assert request.scope.domains == frozenset({"university"})
    assert request.vault_paths == ()
    assert request.instruction.content == b"synthetic requirements b"
    assert request.instruction.label == label(Classification.PUBLIC)
    assert [i.content for i in request.context] == [
        encode_criteria((b"synthetic criterion b",)),
        b"marker-draft-7",
    ]
    assert request.context[0].label == label(Classification.PUBLIC)
    assert request.context[1].label == label(Classification.CONFIDENTIAL)


def test_inputs_follow_plan_order(world: MemoryWorld, store: SchedulingStore) -> None:
    ids = store_plan(world, planned("a"), planned("b"), planned("c", "a", "b", inputs=("b", "a")))
    finish_with_draft(world, ids["a"], b"from a")
    finish_with_draft(world, ids["b"], b"from b")
    request = build(world, store, ids["c"])
    assert isinstance(request, DispatchRequest)
    assert [i.content for i in request.context[1:]] == [b"from b", b"from a"]


def test_thirty_inputs_fit_and_size_over_one_mib_waits(
    world: MemoryWorld, store: SchedulingStore
) -> None:
    keys = [f"t{i}" for i in range(30)]
    ids = store_plan(world, *(planned(k) for k in keys), planned("all", *keys, inputs=keys))
    for key in keys:
        finish_with_draft(world, ids[key], f"draft {key}".encode())
    request = build(world, store, ids["all"])
    assert isinstance(request, DispatchRequest)
    assert len(request.context) == 31  # criteria + 30 drafts; 32 items with the instruction
    big = store_plan(world, planned("p"), planned("q"), planned("r", "p", "q", inputs=("p", "q")))
    finish_with_draft(world, big["p"], b"x" * (600 * 1024))
    finish_with_draft(world, big["q"], b"y" * (600 * 1024))
    assert build(world, store, big["r"]) is WaitReason.INPUT_TOO_LARGE


def test_damaged_content_is_reported_not_built(world: MemoryWorld, store: SchedulingStore) -> None:
    ids = store_plan(world, planned("a"), planned("b", "a", inputs=("a",)))
    finish_with_draft(world, ids["a"])
    digest = str(world.database.query("SELECT digest FROM artifacts")[0][0])
    (world.content._directory / digest).write_bytes(b"altered")
    assert build(world, store, ids["b"]) is WaitReason.CONTENT_DAMAGED
