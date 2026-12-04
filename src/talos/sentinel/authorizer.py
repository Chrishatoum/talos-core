"""Stateful wrapper around the pure policy: checks and spends grants atomically."""

from collections.abc import Callable
from datetime import UTC, datetime

from talos.errors import TalosError
from talos.models import DisclosureRequest
from talos.sentinel.grants import Grants
from talos.sentinel.policy import Decision, evaluate
from talos.sentinel.registry import PolicyRegistry

Clock = Callable[[], datetime]


def utc_now() -> datetime:
    return datetime.now(UTC)


class DisclosureDeniedError(TalosError):
    def __init__(self, decision: Decision) -> None:
        super().__init__(f"disclosure denied: {decision.reason.value}")
        self.decision = decision


class DisclosureAuthorizer:
    def __init__(self, registry: PolicyRegistry, store: Grants, clock: Clock = utc_now) -> None:
        self._registry = registry
        self._store = store
        self._clock = clock

    @property
    def registry(self) -> PolicyRegistry:
        """The destinations decisions are made against."""
        return self._registry

    @property
    def grants(self) -> Grants:
        """The grants decisions are made against and spent from."""
        return self._store

    def authorize(self, request: DisclosureRequest) -> Decision:
        """Call immediately before each transfer. Single-use grants are spent on success."""
        with self._store.lock:
            decision = evaluate(request, self._registry, self._store.usable(), self._clock())
            if decision.allowed:
                self._store.consume(decision.consumed_grant_ids)
            return decision
