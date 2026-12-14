"""Deterministic routing. A pure function: no grants, no model call.

It routes on the task's effective label, so a task fed a restricted draft is restricted.
Sentinel still judges every item immediately before dispatch.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal

from talos.atlas.plan import Role
from talos.memory.scheduling import DestinationState, TaskFacts
from talos.models import Classification, ContentLabel, DestinationKind
from talos.nexus.quota import Budget, QuotaPolicy
from talos.sentinel.registry import PolicyRegistry

_PROCESSORS = (DestinationKind.LOCAL_PROCESSOR, DestinationKind.CLOUD_PROVIDER)
_LOCAL_ONLY = (Classification.RESTRICTED, None)


@dataclass(frozen=True)
class RoutingTable:
    """Trusted wiring: what each destination can do, and the preferred order."""

    capabilities: Mapping[str, frozenset[Role]]
    preference: tuple[str, ...]
    quotas: Mapping[str, QuotaPolicy] = field(default_factory=dict)


@dataclass(frozen=True)
class Route:
    destination_id: str | None
    reason: Literal["chosen", "no_destination", "destination_paused", "policy_blocked"]


def route(
    facts: TaskFacts,
    label: ContentLabel,
    registry: PolicyRegistry,
    table: RoutingTable,
    states: Mapping[str, DestinationState],
    now: datetime,
    excluded_vendors: frozenset[str] | None = frozenset(),
    *,
    budgets: Mapping[str, Budget] | None = None,
    busy: frozenset[str] = frozenset(),
) -> Route:
    """``excluded_vendors`` are the vendors that contributed to a draft under review (D-045).
    ``None`` means the lineage is unknown, so no destination is independent."""
    if excluded_vendors is None:
        return Route(None, "no_destination")
    if not facts.scope or not label.domains <= facts.scope:
        return Route(None, "policy_blocked")
    if label.classification is Classification.SECRET:
        return Route(None, "policy_blocked")
    eligible = []
    for destination_id, roles in table.capabilities.items():
        destination = registry.destination(destination_id)
        if destination is None or not destination.enabled:
            continue
        if destination.kind not in _PROCESSORS or facts.role not in roles:
            continue
        if destination.vendor in excluded_vendors:
            continue
        if (
            label.classification in _LOCAL_ONLY
            and destination.kind is not DestinationKind.LOCAL_PROCESSOR
        ):
            continue
        eligible.append(destination_id)
    if not eligible:
        return Route(None, "no_destination")
    rank = {d: i for i, d in enumerate(table.preference)}
    ordered = sorted(eligible, key=lambda d: (rank.get(d, len(rank)), d))
    open_ = [d for d in ordered if not _paused(states.get(d), now)]
    if not open_:
        return Route(ordered[0], "destination_paused")
    if not table.quotas:
        return Route(open_[0], "chosen")
    scores: dict[str, tuple[int, datetime]] = {}
    for dest in open_:
        policy = table.quotas.get(dest)
        if policy is None:
            continue
        budget = budgets.get(dest) if budgets else None
        if budget is not None and (score := budget.score(policy, facts.role, now)) is not None:
            scores[dest] = score
    candidates = [d for d in open_ if d not in table.quotas or d in scores]
    if not candidates:
        return Route(None, "no_destination")
    available = [d for d in candidates if d not in busy] or candidates
    # Keep unmetered destinations in their configured preference position.
    first = available[0]
    if first in scores:
        first = min((d for d in available if d in scores), key=scores.__getitem__)
    return Route(first, "chosen")


def _paused(state: DestinationState | None, now: datetime) -> bool:
    if state is None:
        return False
    return state.state == "paused" or (state.until is not None and state.until > now)
