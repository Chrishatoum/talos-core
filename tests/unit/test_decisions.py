"""The decision table: what a check result or a reviewer reply leads to (D-040, D-047, D-048)."""

import pytest

from talos.council.decisions import Next, after_checks, after_reply
from talos.council.levels import ReviewLevel
from talos.council.verdict import Outcome

L = ReviewLevel


@pytest.mark.parametrize(
    ("level", "passed", "round_", "budget", "expected"),
    [
        (L.CHECKS, True, 0, 1, Next.ACCEPT),
        (L.INDEPENDENT, True, 0, 1, Next.REVIEW),
        (L.INDEPENDENT_AND_OWNER, True, 1, 2, Next.REVIEW),
        (L.CHECKS, False, 0, 1, Next.REVISE),
        (L.INDEPENDENT, False, 1, 2, Next.REVISE),
        (L.INDEPENDENT, False, 2, 3, Next.REVIEW_FAILED),
        (L.CHECKS, False, 0, 10, Next.REVIEW_FAILED),
        (L.NONE, True, 0, 1, Next.ACCEPT),
    ],
)
def test_after_checks_table(
    level: ReviewLevel, passed: bool, round_: int, budget: int, expected: Next
) -> None:
    assert after_checks(level, passed, round_, budget) is expected


@pytest.mark.parametrize(
    ("level", "outcome", "round_", "budget", "expected"),
    [
        (L.INDEPENDENT, Outcome.PASS, 0, 1, Next.ACCEPT),
        (L.INDEPENDENT_AND_OWNER, Outcome.PASS, 0, 1, Next.AWAIT_OWNER),
        (L.INDEPENDENT, Outcome.FAIL, 0, 1, Next.REVISE),
        (L.INDEPENDENT, Outcome.FAIL, 1, 2, Next.REVISE),
        (L.INDEPENDENT, Outcome.FAIL, 2, 3, Next.REVIEW_FAILED),
        (L.INDEPENDENT_AND_OWNER, Outcome.FAIL, 0, 10, Next.REVIEW_FAILED),
        (L.INDEPENDENT, Outcome.INCONCLUSIVE, 0, 1, Next.REVIEW_INCONCLUSIVE),
        (L.INDEPENDENT, Outcome.MALFORMED, 0, 1, Next.REVIEW_INCOMPLETE),
        (L.INDEPENDENT, None, 0, 1, Next.REVIEW_INCOMPLETE),
        (L.INDEPENDENT_AND_OWNER, None, 2, 3, Next.REVIEW_INCOMPLETE),
    ],
)
def test_after_reply_table(
    level: ReviewLevel, outcome: Outcome | None, round_: int, budget: int, expected: Next
) -> None:
    assert after_reply(level, outcome, round_, budget) is expected


@pytest.mark.parametrize("level", list(ReviewLevel))
def test_owner_versions_never_revise_and_never_accept(level: ReviewLevel) -> None:
    for passed in (True, False):
        step = after_checks(level, passed, 0, 1, owner_version=True)
        assert step not in (Next.REVISE, Next.ACCEPT)
    assert after_checks(level, False, 0, 1, owner_version=True) in (
        Next.REVIEW_FAILED,
        Next.AWAIT_OWNER,
    )
    assert after_reply(level, Outcome.FAIL, 0, 1, owner_version=True) is Next.REVIEW_FAILED
    assert after_reply(level, Outcome.PASS, 0, 1, owner_version=True) is Next.AWAIT_OWNER
    assert after_reply(level, None, 0, 1, owner_version=True) is Next.REVIEW_INCOMPLETE
