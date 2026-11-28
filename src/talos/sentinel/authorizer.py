"""Stateful wrapper around the pure policy: checks and spends grants atomically."""

from collections.abc import Callable
from datetime import UTC, datetime

from talos.models import DisclosureRequest
from talos.sentinel.grants import GrantStore
from talos.sentinel.policy import Decision, evaluate
from talos.sentinel.registry import PolicyRegistry

Clock = Callable[[], datetime]


def utc_now() -> datetime:
    return datetime.now(UTC)


class DisclosureAuthorizer:
    def __init__(self, registry: PolicyRegistry, store: GrantStore, clock: Clock = utc_now) -> None:
        self._registry = registry
        self._store = store
        self._clock = clock

    def authorize(self, request: DisclosureRequest) -> Decision:
        """Call immediately before each transfer. Single-use grants are spent on success."""
        with self._store.lock:
            decision = evaluate(request, self._registry, self._store.usable(), self._clock())
            if decision.allowed:
                self._store.consume(decision.consumed_grant_ids)
            return decision
