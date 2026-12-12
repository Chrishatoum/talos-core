"""Review and revision requests carry exactly the stored items, with their labels and sources
(D-045, D-050)."""

import json
from collections.abc import Iterator
from pathlib import Path

import pytest

from talos.council.criteria import encode_criteria
from talos.council.levels import ReviewLevel
from talos.council.verdict import REVIEW_INSTRUCTION
from talos.forge.dispatcher import DispatchRequest
from talos.forge.journal import AttemptSource
from talos.memory.scheduling import SchedulingStore, WaitReason
from talos.memory.verification import VerificationStore
from talos.models import Classification, Purpose
from talos.nexus.requests import build_request
from talos.nexus.review import ReviewStep
from tests.memory_world import MemoryWorld, label, memory_world
from tests.scheduling_world import finish_with_draft, planned, store_plan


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


def build(world: MemoryWorld, task_id: str) -> DispatchRequest | WaitReason:
    scheduling, verification = stores(world)
    return build_request(
        scheduling.facts(task_id), "fake-local", scheduling, world.records, verification
    )


def the_review(world: MemoryWorld) -> str:
    return str(world.database.query("SELECT task_id FROM tasks WHERE kind = 'review'")[0][0])


def reviewed_plan(world: MemoryWorld) -> tuple[dict[str, str], str, str]:
    ids = store_plan(
        world,
        planned("u"),
        planned("w", "u", inputs=("u",), criteria=("one", "two"), level=ReviewLevel.INDEPENDENT),
    )
    upstream = finish_with_draft(
        world, ids["u"], b"upstream draft", label(Classification.CONFIDENTIAL), vendor="c"
    )
    advance(world)
    writer = finish_with_draft(
        world,
        ids["w"],
        b"writer draft",
        label(Classification.INTERNAL),
        vendor="b",
        sources=(AttemptSource(kind="input", reference=upstream),),
    )
    advance(world)
    return ids, upstream, writer


def test_work_request_records_input_sources(world: MemoryWorld) -> None:
    ids = store_plan(world, planned("u"), planned("w", "u", inputs=("u",)))
    upstream = finish_with_draft(world, ids["u"])
    request = build(world, ids["w"])
    assert isinstance(request, DispatchRequest)
    assert request.sources == (AttemptSource(kind="input", reference=upstream),)


def test_review_request_carries_exact_version_and_writer_inputs(world: MemoryWorld) -> None:
    _, upstream, writer = reviewed_plan(world)
    request = build(world, the_review(world))
    assert isinstance(request, DispatchRequest)
    assert request.purpose is Purpose.REVIEW
    assert request.instruction.content == REVIEW_INSTRUCTION
    assert [item.content for item in request.context] == [
        b"synthetic requirements w",
        encode_criteria((b"one", b"two")),
        b"writer draft",
        b"upstream draft",
    ]
    assert [item.label.classification for item in request.context] == [
        Classification.PUBLIC,
        Classification.PUBLIC,
        Classification.INTERNAL,
        Classification.CONFIDENTIAL,
    ]
    assert request.sources == (
        AttemptSource(kind="reviewed_draft", reference=writer),
        AttemptSource(kind="input", reference=upstream),
    )
    review_facts = stores(world)[0].facts(the_review(world))
    assert review_facts.label.classification is Classification.CONFIDENTIAL


def test_revision_request_carries_previous_draft_and_corrections_with_labels(
    world: MemoryWorld,
) -> None:
    ids, upstream, writer = reviewed_plan(world)
    review = the_review(world)
    reply = {
        "verdict": "fail",
        "criteria": [{"id": "c1", "result": "pass"}, {"id": "c2", "result": "fail"}],
        "corrections": "synthetic corrections",
    }
    finish_with_draft(world, review, json.dumps(reply).encode(), vendor="a")
    advance(world)
    request = build(world, ids["w"])
    assert isinstance(request, DispatchRequest)
    assert request.purpose is Purpose.EXECUTION
    assert [item.content for item in request.context] == [
        encode_criteria((b"one", b"two")),
        b"upstream draft",
        b"writer draft",
        b"synthetic corrections",
    ]
    assert request.context[2].label.classification is Classification.INTERNAL
    review_label = stores(world)[0].facts(review).label
    assert request.context[3].label == review_label
    verification = str(
        world.database.query(
            "SELECT verification_id FROM verifications WHERE review_task IS NOT NULL"
        )[0][0]
    )
    assert request.sources == (
        AttemptSource(kind="input", reference=upstream),
        AttemptSource(kind="previous_draft", reference=writer),
        AttemptSource(kind="corrections", reference=verification),
    )


def test_revision_after_failed_checks_carries_no_corrections(world: MemoryWorld) -> None:
    from talos.council.checks import StructureChecks

    ids = store_plan(
        world, planned("w", level=ReviewLevel.CHECKS, checks=StructureChecks(max_bytes=2))
    )
    writer = finish_with_draft(world, ids["w"], b"too long")
    advance(world)
    request = build(world, ids["w"])
    assert isinstance(request, DispatchRequest)
    assert [item.content for item in request.context][1:] == [b"too long"]
    assert request.sources == (AttemptSource(kind="previous_draft", reference=writer),)


def test_oversized_review_waits_input_too_large(world: MemoryWorld) -> None:
    ids = store_plan(world, planned("w", level=ReviewLevel.INDEPENDENT))
    finish_with_draft(world, ids["w"], b"x" * (1024 * 1024 - 100))
    advance(world)
    assert build(world, the_review(world)) is WaitReason.INPUT_TOO_LARGE


def test_damaged_reviewed_draft_waits_content_damaged(world: MemoryWorld) -> None:
    ids = store_plan(world, planned("w", level=ReviewLevel.INDEPENDENT))
    finish_with_draft(world, ids["w"], b"draft to damage")
    advance(world)
    digest = str(world.database.query("SELECT digest FROM artifacts")[0][0])
    (world.content._directory / digest).write_bytes(b"altered")
    assert build(world, the_review(world)) is WaitReason.CONTENT_DAMAGED
