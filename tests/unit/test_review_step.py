"""The review step: from a finished draft to acceptance, idempotent and atomic (D-040, D-045 to
D-049). Writers run on vendor ``a``; reviewers on vendor ``c`` unless a test says otherwise."""

import json
from collections.abc import Iterator
from pathlib import Path

import pytest

from talos.council.checks import StructureChecks
from talos.council.levels import ReviewLevel
from talos.forge.contract import ProviderStatus
from talos.forge.journal import AttemptSource
from talos.memory.scheduling import SchedulingStore
from talos.memory.verification import VerificationStore
from talos.nexus.review import ReviewStep
from tests.memory_world import MemoryWorld, memory_world
from tests.scheduling_world import finish_with_draft, planned, store_plan

L = ReviewLevel


@pytest.fixture
def world(tmp_path: Path) -> Iterator[MemoryWorld]:
    with memory_world(tmp_path / "state") as built:
        yield built


def step(world: MemoryWorld) -> ReviewStep:
    return ReviewStep(
        VerificationStore(world.database, world.content, world.clock),
        SchedulingStore(world.database, world.content, world.clock),
    )


def verdict(answer: str = "pass", second: str = "pass", corrections: str = "") -> bytes:
    return json.dumps(
        {
            "verdict": answer,
            "criteria": [{"id": "c1", "result": "pass"}, {"id": "c2", "result": second}],
            "corrections": corrections,
        }
    ).encode()


def plan(world: MemoryWorld, level: ReviewLevel, **extra: object) -> dict[str, str]:
    return store_plan(
        world,
        planned("w", criteria=("one", "two"), level=level, **extra),  # type: ignore[arg-type]
        planned("d", "w", inputs=("w",)),
    )


def task(world: MemoryWorld, task_id: str) -> tuple[object, ...]:
    return world.database.query(
        "SELECT state, acceptance, revision_round, attempt_budget FROM tasks WHERE task_id = ?",
        (task_id,),
    )[0]


def review_task(world: MemoryWorld) -> str:
    rows = world.database.query(
        "SELECT task_id FROM tasks WHERE kind = 'review' AND state = 'pending'"
    )
    assert len(rows) == 1
    return str(rows[0][0])


def review(world: MemoryWorld, reply: bytes | None, *, vendor: str = "c", status=None) -> None:  # type: ignore[no-untyped-def]
    finish_with_draft(
        world,
        review_task(world),
        reply or b"",
        vendor=vendor,
        status=status or ProviderStatus.SUCCESS,
    )
    step(world).advance()


def dump(world: MemoryWorld) -> dict[str, list[tuple[object, ...]]]:
    tables = [
        str(r[0])
        for r in world.database.query("SELECT name FROM sqlite_master WHERE type = 'table'")
    ]
    return {t: world.database.query(f"SELECT * FROM {t} ORDER BY 1") for t in tables}  # noqa: S608


def test_none_accepts_and_marks_not_reviewed(world: MemoryWorld) -> None:
    ids = plan(world, L.NONE)
    finish_with_draft(world, ids["w"])
    step(world).advance()
    assert task(world, ids["w"])[:2] == ("draft_ready", "accepted")
    assert world.database.query("SELECT level, checks, review_task FROM verifications") == [
        ("none", "skipped", None)
    ]


def test_checks_pass_accepts_and_failing_checks_revise_without_review(world: MemoryWorld) -> None:
    ids = plan(world, L.CHECKS, checks=StructureChecks(headings=("# Summary",)))
    finish_with_draft(world, ids["w"], b"no heading")
    step(world).advance()
    assert task(world, ids["w"]) == ("pending", "drafting", 1, 2)
    assert world.database.query("SELECT count(*) FROM tasks WHERE kind = 'review'") == [(0,)]
    finish_with_draft(world, ids["w"], b"# Summary\nfixed")
    step(world).advance()
    assert task(world, ids["w"])[:2] == ("draft_ready", "accepted")


def test_failing_check_is_not_overruled_by_a_pass(world: MemoryWorld) -> None:
    ids = plan(world, L.INDEPENDENT, checks=StructureChecks(max_bytes=4))
    finish_with_draft(world, ids["w"], b"too long a draft")
    step(world).advance()
    assert world.database.query("SELECT count(*) FROM tasks WHERE kind = 'review'") == [(0,)]
    assert world.database.query("SELECT checks, verdict FROM verifications") == [("failed", None)]
    assert task(world, ids["w"])[1] != "accepted"


def test_independent_opens_one_review_task(world: MemoryWorld) -> None:
    ids = plan(world, L.INDEPENDENT)
    finish_with_draft(world, ids["w"])
    step(world).advance()
    step(world).advance()
    assert world.database.query("SELECT count(*) FROM tasks WHERE kind = 'review'") == [(1,)]
    assert task(world, ids["w"])[1] == "under_review"


@pytest.mark.parametrize(
    ("level", "acceptance"),
    [(L.INDEPENDENT, "accepted"), (L.INDEPENDENT_AND_OWNER, "awaiting_owner")],
)
def test_valid_pass_accepts_and_owner_level_awaits_owner(
    world: MemoryWorld, level: ReviewLevel, acceptance: str
) -> None:
    ids = plan(world, level)
    finish_with_draft(world, ids["w"])
    step(world).advance()
    review(world, verdict())
    assert task(world, ids["w"])[:2] == ("draft_ready", acceptance)
    assert world.database.query("SELECT verdict, reviewer_vendor FROM verifications") == [
        ("pass", "c")
    ]


def test_valid_fail_revises_until_round_two_then_waits_for_owner(world: MemoryWorld) -> None:
    ids = plan(world, L.INDEPENDENT)
    for round_ in (1, 2):
        finish_with_draft(world, ids["w"])
        step(world).advance()
        review(world, verdict("fail", "fail", "fix two"), vendor=["c", "d", "e"][round_ - 1])
        assert task(world, ids["w"])[:3] == ("pending", "drafting", round_)
    finish_with_draft(world, ids["w"])
    step(world).advance()
    review(world, verdict("fail", "fail", "still wrong"), vendor="f")
    assert task(world, ids["w"]) == ("draft_ready", "review_failed", 2, 3)
    assert world.database.query("SELECT count(*) FROM revisions") == [(2,)]


def at_ceiling(world: MemoryWorld, task_id: str) -> None:
    """Plans cap a checked task's budget at 8; owner retries can still raise it to 10."""
    with world.database.transaction():
        world.database.execute("UPDATE tasks SET attempt_budget = 10 WHERE task_id = ?", (task_id,))


def test_budget_ten_ends_review_failed(world: MemoryWorld) -> None:
    ids = plan(world, L.CHECKS, checks=StructureChecks(max_bytes=1), budget=8)
    at_ceiling(world, ids["w"])
    finish_with_draft(world, ids["w"], b"too long")
    step(world).advance()
    assert task(world, ids["w"]) == ("draft_ready", "review_failed", 0, 10)


def test_inconclusive_waits_without_spending_a_round(world: MemoryWorld) -> None:
    ids = plan(world, L.INDEPENDENT)
    finish_with_draft(world, ids["w"])
    step(world).advance()
    review(world, verdict("inconclusive", "unclear"))
    assert task(world, ids["w"]) == ("draft_ready", "review_inconclusive", 0, 1)


@pytest.mark.parametrize(
    ("reply", "status"),
    [
        (None, ProviderStatus.TIMEOUT),
        (None, ProviderStatus.PROVIDER_ERROR),
        (b"not json at all", ProviderStatus.SUCCESS),
        (verdict().replace(b'"c2"', b'"c9"'), ProviderStatus.SUCCESS),
    ],
)
def test_timeout_failure_and_malformed_spend_no_round(
    world: MemoryWorld, reply: bytes | None, status: ProviderStatus
) -> None:
    ids = plan(world, L.INDEPENDENT)
    finish_with_draft(world, ids["w"])
    step(world).advance()
    review(world, reply, status=status)
    assert task(world, ids["w"]) == ("draft_ready", "review_incomplete", 0, 1)
    assert world.database.query("SELECT count(*) FROM revisions") == [(0,)]


@pytest.mark.parametrize("how", ["interrupted", "cancelled"])
def test_interruption_and_cancellation_spend_no_round(world: MemoryWorld, how: str) -> None:
    ids = plan(world, L.INDEPENDENT)
    finish_with_draft(world, ids["w"])
    step(world).advance()
    reviewer = review_task(world)
    scheduling = SchedulingStore(world.database, world.content, world.clock)
    if how == "interrupted":
        from tests.scheduling_world import start_attempt

        world.journal.interrupt(start_attempt(world, reviewer))
    else:
        scheduling.request_cancel(reviewer)
    step(world).advance()
    assert task(world, ids["w"]) == ("draft_ready", "review_incomplete", 0, 1)


def test_late_reply_for_older_version_is_stale_even_with_identical_bytes(
    world: MemoryWorld,
) -> None:
    ids = plan(world, L.INDEPENDENT)
    finish_with_draft(world, ids["w"], b"same bytes")
    step(world).advance()
    first_review = review_task(world)
    with world.database.transaction():  # a newer version of the same draft, identical bytes
        world.database.execute(
            "UPDATE tasks SET state = 'pending', ended_at = NULL, attempt_budget = 2,"
            " acceptance = 'drafting'"
            " WHERE task_id = ?",
            (ids["w"],),
        )
    finish_with_draft(world, ids["w"], b"same bytes")
    finish_with_draft(world, first_review, verdict(), vendor="c")
    step(world).advance()
    assert world.database.query("SELECT outcome FROM review_replies") == [("stale",)]
    assert task(world, ids["w"])[1] == "under_review"  # the newer version's own review
    assert world.database.query(
        "SELECT verdict FROM verifications ORDER BY created_at, verification_id"
    ) == [(None,), (None,)]


def test_contributor_verdict_is_refused_at_save(world: MemoryWorld) -> None:
    ids = plan(world, L.INDEPENDENT)
    finish_with_draft(world, ids["w"])  # vendor a
    step(world).advance()
    review(world, verdict(), vendor="a")
    assert world.database.query("SELECT outcome FROM review_replies") == [("contributor",)]
    assert task(world, ids["w"])[:2] == ("draft_ready", "review_incomplete")


def test_upstream_contributor_verdict_is_refused_at_save(world: MemoryWorld) -> None:
    ids = store_plan(
        world,
        planned("u"),
        planned("w", "u", inputs=("u",), criteria=("one", "two"), level=L.INDEPENDENT),
    )
    upstream = finish_with_draft(world, ids["u"], vendor="c")
    step(world).advance()
    finish_with_draft(world, ids["w"], sources=(AttemptSource(kind="input", reference=upstream),))
    step(world).advance()
    review(world, verdict(), vendor="c")
    assert world.database.query("SELECT outcome FROM review_replies") == [("contributor",)]


def test_unknown_lineage_is_refused_at_save(world: MemoryWorld) -> None:
    ids = plan(world, L.INDEPENDENT)
    finish_with_draft(world, ids["w"], vendor=None)
    step(world).advance()
    review(world, verdict(), vendor="c")
    assert world.database.query("SELECT outcome FROM review_replies") == [("contributor",)]


def test_damaged_draft_waits_for_the_owner(world: MemoryWorld) -> None:
    ids = plan(world, L.CHECKS)
    finish_with_draft(world, ids["w"], b"to be damaged")
    digest = str(world.database.query("SELECT digest FROM artifacts")[0][0])
    path = next(p for p in world.content._directory.rglob("*") if p.name == digest)
    path.write_bytes(b"tampered")
    step(world).advance()
    assert task(world, ids["w"]) == ("draft_ready", "review_incomplete", 0, 1)
    assert world.database.query("SELECT count(*) FROM verifications") == [(0,)]


def test_advance_twice_is_a_no_op(world: MemoryWorld) -> None:
    ids = plan(world, L.INDEPENDENT)
    finish_with_draft(world, ids["w"])
    step(world).advance()
    review(world, verdict("fail", "fail", "fix"))
    before = dump(world)
    step(world).advance()
    assert dump(world) == before


def test_reply_and_its_state_change_commit_together(
    world: MemoryWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    ids = plan(world, L.INDEPENDENT)
    finish_with_draft(world, ids["w"])
    step(world).advance()
    finish_with_draft(world, review_task(world), verdict("fail", "fail", "fix"), vendor="c")

    def crash(*args: object) -> None:
        raise RuntimeError("simulated crash")

    monkeypatch.setattr(VerificationStore, "_start_revision", crash)
    with pytest.raises(RuntimeError):
        step(world).advance()
    assert world.database.query("SELECT count(*) FROM review_replies") == [(0,)]
    assert world.database.query("SELECT verdict FROM verifications") == [(None,)]
    monkeypatch.undo()
    step(world).advance()
    step(world).advance()
    assert task(world, ids["w"])[:3] == ("pending", "drafting", 1)
    assert world.database.query("SELECT count(*) FROM revisions") == [(1,)]


def test_crash_between_steps_is_recovered(tmp_path: Path) -> None:
    state = tmp_path / "state"
    with memory_world(state) as world:
        ids = plan(world, L.INDEPENDENT)
        finish_with_draft(world, ids["w"])
        step(world).advance()  # the review task is committed; the process then stops
        finish_with_draft(world, review_task(world), verdict("fail", "fail", "fix"), vendor="c")
    for _ in range(3):  # each restart repeats the step
        with memory_world(state) as reopened:
            step(reopened).advance()
    with memory_world(state) as final:
        assert task(final, ids["w"])[:3] == ("pending", "drafting", 1)
        assert final.database.query("SELECT count(*) FROM revisions") == [(1,)]
        assert final.database.query("SELECT count(*) FROM tasks WHERE kind = 'review'") == [(1,)]
        assert final.database.query("SELECT count(*) FROM review_replies") == [(1,)]
