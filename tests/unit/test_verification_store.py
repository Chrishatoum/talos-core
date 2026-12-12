"""The verification store: one result per version, one revision per verdict (D-046, D-048,
D-049). Every method is one transaction."""

from collections.abc import Iterator
from pathlib import Path

import pytest

from talos.council.decisions import Next
from talos.council.levels import ReviewLevel
from talos.council.verdict import Outcome, Verdict
from talos.errors import ConflictError, StateError
from talos.forge.contract import ProviderStatus
from talos.memory.scheduling import SchedulingStore
from talos.memory.verification import Draft, VerificationStore
from talos.models import Classification
from tests.memory_world import MemoryWorld, label, memory_world
from tests.scheduling_world import finish_with_draft, planned, store_plan

MARKER = b"synthetic-corrections-marker-5"


@pytest.fixture
def world(tmp_path: Path) -> Iterator[MemoryWorld]:
    with memory_world(tmp_path / "state") as built:
        yield built


@pytest.fixture
def store(world: MemoryWorld) -> VerificationStore:
    return VerificationStore(world.database, world.content, world.clock)


def scheduling(world: MemoryWorld) -> SchedulingStore:
    return SchedulingStore(world.database, world.content, world.clock)


def writer(world: MemoryWorld, level: ReviewLevel = ReviewLevel.INDEPENDENT) -> dict[str, str]:
    return store_plan(
        world, planned("w", criteria=("one", "two"), level=level), planned("d", "w", inputs=("w",))
    )


def one_draft(store: VerificationStore) -> Draft:
    drafts = store.drafts_to_verify()
    assert len(drafts) == 1
    return drafts[0]


def row(world: MemoryWorld, sql: str, *parameters: object) -> tuple[object, ...]:
    return world.database.query(sql, parameters)[0]


def ended_review(world: MemoryWorld, store: VerificationStore, review_task: str, reply: bytes):  # type: ignore[no-untyped-def]
    finish_with_draft(world, review_task, reply, vendor="c")
    reviews = store.reviews_to_settle()
    assert [r.review_task for r in reviews] == [review_task]
    return reviews[0]


def opened(review: str | None) -> str:
    assert review is not None
    return review


def test_drafts_to_verify_lists_only_unverified_latest_drafts(
    world: MemoryWorld, store: VerificationStore
) -> None:
    ids = writer(world)
    assert store.drafts_to_verify() == ()
    execution = finish_with_draft(world, ids["w"])
    draft = one_draft(store)
    assert (draft.task_id, draft.execution_id, draft.level, draft.round) == (
        ids["w"],
        execution,
        ReviewLevel.INDEPENDENT,
        0,
    )
    assert draft.criteria_count == 2
    store.accept(draft, "skipped")
    assert store.drafts_to_verify() == ()


def test_open_review_creates_one_task_and_repeating_raises(
    world: MemoryWorld, store: VerificationStore
) -> None:
    ids = writer(world)
    finish_with_draft(world, ids["w"])
    draft = one_draft(store)
    review = opened(store.open_review(draft, "passed", label()))
    assert row(
        world,
        "SELECT kind, role, reviews_execution, attempt_budget, acceptance, state, criteria_count"
        " FROM tasks WHERE task_id = ?",
        review,
    ) == ("review", "reviewer", draft.execution_id, 1, "not_applicable", "pending", 2)
    assert world.database.query(
        "SELECT depends_on FROM dependencies WHERE task_id = ?", (review,)
    ) == [(ids["w"],)]
    assert row(world, "SELECT acceptance FROM tasks WHERE task_id = ?", ids["w"]) == (
        "under_review",
    )
    with pytest.raises(ConflictError):
        store.open_review(draft, "passed", label())
    assert world.database.query("SELECT count(*) FROM tasks WHERE kind = 'review'") == [(1,)]


def failing(corrections: bytes = MARKER) -> Verdict:
    return Verdict(Outcome.FAIL, 1, 1, 0, corrections)


def test_record_reply_twice_for_one_execution_raises(
    world: MemoryWorld, store: VerificationStore
) -> None:
    ids = writer(world)
    finish_with_draft(world, ids["w"])
    review = opened(store.open_review(one_draft(store), "passed", label()))
    ended = ended_review(world, store, review, b"reply")
    store.settle_review(ended, "valid", failing(), Next.REVIEW_INCONCLUSIVE)
    assert store.reviews_to_settle() == ()
    with pytest.raises(ConflictError):
        store.settle_review(ended, "valid", failing(), Next.REVISE)
    assert row(
        world, "SELECT revision_round, acceptance FROM tasks WHERE task_id = ?", ids["w"]
    ) == (
        0,
        "review_inconclusive",
    )


def test_settle_with_revise_starts_exactly_one_revision(
    world: MemoryWorld, store: VerificationStore
) -> None:
    ids = writer(world)
    finish_with_draft(world, ids["w"])
    review = opened(store.open_review(one_draft(store), "passed", label()))
    store.settle_review(
        ended_review(world, store, review, b"reply"), "valid", failing(), Next.REVISE
    )
    assert row(
        world,
        "SELECT state, revision_round, attempt_budget, acceptance, ended_at FROM tasks"
        " WHERE task_id = ?",
        ids["w"],
    ) == ("pending", 1, 2, "drafting", None)
    assert row(world, "SELECT verdict, reviewer_vendor, criteria_failed FROM verifications") == (
        "fail",
        "c",
        1,
    )
    assert world.database.query("SELECT started_by, round FROM revisions") == [("automatic", 1)]


def test_start_revision_twice_for_one_verification_raises_and_changes_nothing(
    world: MemoryWorld, store: VerificationStore
) -> None:
    ids = writer(world, ReviewLevel.CHECKS)
    finish_with_draft(world, ids["w"])
    store.fail_checks(one_draft(store), "revise")
    before = world.database.query("SELECT * FROM tasks ORDER BY task_id")
    verification = str(row(world, "SELECT verification_id FROM verifications")[0])
    with pytest.raises(ConflictError):
        store.start_revision(verification, "automatic")
    assert world.database.query("SELECT * FROM tasks ORDER BY task_id") == before
    assert world.database.query("SELECT count(*) FROM revisions") == [(1,)]


def test_third_automatic_round_is_refused_by_the_database(
    world: MemoryWorld, store: VerificationStore
) -> None:
    ids = writer(world, ReviewLevel.CHECKS)
    for _ in range(2):
        finish_with_draft(world, ids["w"])
        store.fail_checks(one_draft(store), "revise")
    finish_with_draft(world, ids["w"])
    draft = one_draft(store)
    assert draft.round == 2
    with pytest.raises(ConflictError):
        store.fail_checks(draft, "revise")
    assert row(world, "SELECT revision_round, state FROM tasks WHERE task_id = ?", ids["w"]) == (
        2,
        "draft_ready",
    )
    store.fail_checks(draft, "review_failed")
    assert row(world, "SELECT acceptance FROM tasks WHERE task_id = ?", ids["w"]) == (
        "review_failed",
    )


def test_revision_invalidates_earlier_verifications(
    world: MemoryWorld, store: VerificationStore
) -> None:
    ids = writer(world, ReviewLevel.CHECKS)
    finish_with_draft(world, ids["w"])
    store.fail_checks(one_draft(store), "revise")
    assert world.database.query("SELECT invalidated_at IS NOT NULL FROM verifications") == [(1,)]
    finish_with_draft(world, ids["w"])
    store.accept(one_draft(store), "passed")
    assert world.database.query(
        "SELECT round, checks, invalidated_at IS NULL FROM verifications ORDER BY round"
    ) == [(0, "failed", 0), (1, "passed", 1)]


def test_corrections_stored_as_content_never_in_rows(
    world: MemoryWorld, store: VerificationStore
) -> None:
    ids = writer(world)
    finish_with_draft(world, ids["w"])
    review = opened(store.open_review(one_draft(store), "passed", label()))
    store.settle_review(
        ended_review(world, store, review, b"reply"), "valid", failing(), Next.REVISE
    )
    digest = str(row(world, "SELECT corrections_digest FROM verifications")[0])
    assert world.content.read(digest) == MARKER
    tables = [
        str(r[0])
        for r in world.database.query("SELECT name FROM sqlite_master WHERE type = 'table'")
    ]
    for table in tables:
        for values in world.database.query(f"SELECT * FROM {table}"):  # noqa: S608
            assert MARKER.decode() not in repr(values), table
    previous, corrections, verification = store.revision_sources(ids["w"]) or ("", "", "")
    assert corrections == digest
    assert previous == row(world, "SELECT execution_id FROM verifications")[0]
    assert verification == row(world, "SELECT verification_id FROM verifications")[0]


def test_failed_checks_revision_has_no_corrections(
    world: MemoryWorld, store: VerificationStore
) -> None:
    ids = writer(world, ReviewLevel.CHECKS)
    assert store.revision_sources(ids["w"]) is None
    execution = finish_with_draft(world, ids["w"])
    store.fail_checks(one_draft(store), "revise")
    sources = store.revision_sources(ids["w"])
    assert sources is not None
    assert sources[:2] == (execution, None)


def test_settle_without_a_reply_records_no_reply_and_spends_nothing(
    world: MemoryWorld, store: VerificationStore
) -> None:
    ids = writer(world)
    finish_with_draft(world, ids["w"])
    review = opened(store.open_review(one_draft(store), "passed", label()))
    finish_with_draft(world, review, status=ProviderStatus.TIMEOUT, vendor="c")
    ended = store.reviews_to_settle()[0]
    assert ended.execution_id is not None and not ended.has_reply
    store.settle_review(ended, None, None, Next.REVIEW_INCOMPLETE)
    assert world.database.query("SELECT outcome FROM review_replies") == [("no_reply",)]
    assert row(
        world, "SELECT acceptance, revision_round FROM tasks WHERE task_id = ?", ids["w"]
    ) == (
        "review_incomplete",
        0,
    )
    assert store.reviews_to_settle() == ()


def test_stale_settle_changes_no_writer(world: MemoryWorld, store: VerificationStore) -> None:
    ids = writer(world)
    finish_with_draft(world, ids["w"])
    review = opened(store.open_review(one_draft(store), "passed", label()))
    ended = ended_review(world, store, review, b"reply")
    before = world.database.query("SELECT * FROM tasks WHERE task_id = ?", (ids["w"],))
    store.settle_review(ended, "stale", None, None)
    assert world.database.query("SELECT * FROM tasks WHERE task_id = ?", (ids["w"],)) == before
    assert world.database.query("SELECT outcome FROM review_replies") == [("stale",)]
    assert row(world, "SELECT verdict FROM verifications") == (None,)


def test_valid_outcome_needs_a_verdict(world: MemoryWorld, store: VerificationStore) -> None:
    ids = writer(world)
    finish_with_draft(world, ids["w"])
    review = opened(store.open_review(one_draft(store), "passed", label()))
    ended = ended_review(world, store, review, b"reply")
    with pytest.raises(StateError):
        store.settle_review(ended, "valid", None, Next.ACCEPT)
    assert world.database.query("SELECT count(*) FROM review_replies") == [(0,)]


def test_facts_report_unverified_dependencies(world: MemoryWorld, store: VerificationStore) -> None:
    ids = writer(world)
    finish_with_draft(world, ids["w"])
    facts = scheduling(world).facts(ids["d"])
    assert facts.unverified == (ids["w"],)
    writer_facts = scheduling(world).facts(ids["w"])
    assert (writer_facts.kind, writer_facts.level, writer_facts.acceptance) == (
        "work",
        ReviewLevel.INDEPENDENT,
        "drafting",
    )
    review = opened(store.open_review(one_draft(store), "passed", label(Classification.INTERNAL)))
    review_facts = scheduling(world).facts(review)
    assert review_facts.kind == "review"
    assert review_facts.reviews_execution == row(world, "SELECT execution_id FROM verifications")[0]
    assert review_facts.unverified == ()
    store.settle_review(
        ended_review(world, store, review, b"reply"),
        "valid",
        Verdict(Outcome.PASS, 2, 0, 0, b""),
        Next.ACCEPT,
    )
    assert scheduling(world).facts(ids["d"]).unverified == ()


def test_level_none_drafts_never_hold_dependents(world: MemoryWorld) -> None:
    ids = store_plan(world, planned("w"), planned("d", "w", inputs=("w",)))
    finish_with_draft(world, ids["w"])
    assert scheduling(world).facts(ids["d"]).unverified == ()


def test_reopen_after_review_retry(world: MemoryWorld, store: VerificationStore) -> None:
    ids = writer(world)
    finish_with_draft(world, ids["w"])
    review = opened(store.open_review(one_draft(store), "passed", label()))
    finish_with_draft(world, review, status=ProviderStatus.TIMEOUT, vendor="c")
    store.settle_review(store.reviews_to_settle()[0], None, None, Next.REVIEW_INCOMPLETE)
    scheduling(world).retry(review)
    store.reopen_reviews()
    assert row(world, "SELECT acceptance FROM tasks WHERE task_id = ?", ids["w"]) == (
        "under_review",
    )
