"""What a check result or a reviewer reply leads to (D-040, D-047, D-048).

Only a recorded failure, a failed check or a valid ``fail`` verdict, starts an automatic
revision, at most two rounds and never past the largest attempt budget. Anything without a
valid reply waits for the owner and spends nothing.
"""

from enum import StrEnum

from talos.council.levels import ReviewLevel
from talos.council.verdict import Outcome

MAX_ROUNDS = 2
MAX_BUDGET = 10


class Next(StrEnum):
    ACCEPT = "accept"
    AWAIT_OWNER = "await_owner"
    REVIEW = "review"
    REVISE = "revise"
    REVIEW_FAILED = "review_failed"
    REVIEW_INCONCLUSIVE = "review_inconclusive"
    REVIEW_INCOMPLETE = "review_incomplete"


def _revise_or_fail(round_: int, budget: int) -> Next:
    if round_ < MAX_ROUNDS and budget < MAX_BUDGET:
        return Next.REVISE
    return Next.REVIEW_FAILED


def after_checks(level: ReviewLevel, passed: bool, round_: int, budget: int) -> Next:
    if level is ReviewLevel.NONE:
        return Next.ACCEPT
    if not passed:
        return _revise_or_fail(round_, budget)
    if level is ReviewLevel.CHECKS:
        return Next.ACCEPT
    return Next.REVIEW


def after_reply(level: ReviewLevel, outcome: Outcome | None, round_: int, budget: int) -> Next:
    if outcome is None or outcome is Outcome.MALFORMED:
        return Next.REVIEW_INCOMPLETE
    if outcome is Outcome.INCONCLUSIVE:
        return Next.REVIEW_INCONCLUSIVE
    if outcome is Outcome.FAIL:
        return _revise_or_fail(round_, budget)
    if level is ReviewLevel.INDEPENDENT_AND_OWNER:
        return Next.AWAIT_OWNER
    return Next.ACCEPT
