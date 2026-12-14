"""Trusted quota reports and conservative estimates, in whole percentage points."""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta


@dataclass(frozen=True)
class Allowance:
    session: int
    weekly: int

    def __post_init__(self) -> None:
        if any(type(n) is not int or not 0 <= n <= 100 for n in (self.session, self.weekly)):
            raise ValueError("quota percentages must be integers from 0 to 100")


@dataclass(frozen=True)
class QuotaPolicy:
    reserve: Allowance
    estimates: Mapping[str, Allowance]  # task role -> cost per dispatch
    max_age: timedelta = timedelta(minutes=5)

    def __post_init__(self) -> None:
        if self.max_age <= timedelta(0) or any(
            min(cost.session, cost.weekly) == 0 for cost in self.estimates.values()
        ):
            raise ValueError("quota age and estimated costs must be positive")


@dataclass(frozen=True)
class QuotaReport:
    remaining: Allowance
    observed: datetime
    session_reset: datetime
    weekly_reset: datetime

    def __post_init__(self) -> None:
        if (
            any(
                t.utcoffset() is None
                for t in (self.observed, self.session_reset, self.weekly_reset)
            )
            or min(self.session_reset, self.weekly_reset) <= self.observed
        ):
            raise ValueError("quota times must be aware with resets after observation")


@dataclass
class Budget:
    """Local deductions never modify the provider's observation."""

    report: QuotaReport
    session_used: int = 0
    weekly_used: int = 0

    def score(self, policy: QuotaPolicy, role: str, now: datetime) -> tuple[int, datetime] | None:
        r = self.report
        cost = policy.estimates.get(role)
        if (
            cost is None
            or not r.observed <= now < r.observed + policy.max_age
            or now >= min(r.session_reset, r.weekly_reset)
        ):
            return None
        session = r.remaining.session - self.session_used - policy.reserve.session - cost.session
        weekly = r.remaining.weekly - self.weekly_used - policy.reserve.weekly - cost.weekly
        if min(session, weekly) < 0:
            return None
        # Prefer more room in the limiting window, then the earlier reset.
        return -min(session, weekly), min(r.session_reset, r.weekly_reset)

    def charge(self, cost: Allowance) -> None:
        self.session_used += cost.session
        self.weekly_used += cost.weekly

    def release(self, cost: Allowance) -> None:
        self.session_used -= cost.session
        self.weekly_used -= cost.weekly
