"""The grants a disclosure would need (D-056).

Pure: given a request and the usable grants, the fewest new grants that make ``evaluate``
allow it, following the policy's own rules: a standing grant per uncovered (domain, category)
pair of INTERNAL content to a cloud provider, and single-use exact grants per CONFIDENTIAL
item occurrence. Content no grant can release is refused. Nothing here issues a grant.
"""

from collections.abc import Sequence
from datetime import datetime
from itertools import product

from talos.errors import PolicyError
from talos.models import Classification, DestinationKind, DisclosureRequest
from talos.sentinel.grants import DisclosureGrant, ExactGrant, StandingGrant
from talos.sentinel.policy import ReasonCode, evaluate
from talos.sentinel.registry import PolicyRegistry

_RESOLVABLE = frozenset({ReasonCode.STANDING_GRANT_REQUIRED, ReasonCode.EXACT_GRANT_REQUIRED})


def required_grants(
    request: DisclosureRequest,
    registry: PolicyRegistry,
    grants: Sequence[DisclosureGrant],
    now: datetime,
    expires_at: datetime,
    id_prefix: str,
) -> tuple[DisclosureGrant, ...]:
    if expires_at <= now:
        raise PolicyError("a proposed grant must expire in the future")
    decision = evaluate(request, registry, grants, now)
    if decision.allowed:
        return ()
    if decision.reason not in _RESOLVABLE:
        raise PolicyError(f"no grant can allow this disclosure: {decision.reason.value}")
    destination = registry.destination(request.destination_id)
    if destination is None or destination.kind is not DestinationKind.CLOUD_PROVIDER:
        raise PolicyError("no grant can allow this disclosure")
    live = [g for g in grants if g.expires_at > now]
    standing = {
        (g.domain, g.category)
        for g in live
        if type(g) is StandingGrant
        and g.destination_id == destination.destination_id
        and g.purpose is request.purpose
    }
    exact = [
        g
        for g in live
        if type(g) is ExactGrant
        and g.destination_id == destination.destination_id
        and g.purpose is request.purpose
    ]
    used: set[str] = set()
    proposed: list[DisclosureGrant] = []

    def scope(domain: str, category: str) -> dict[str, object]:
        return {
            "grant_id": f"{id_prefix}-{len(proposed) + 1}",
            "domain": domain,
            "category": category,
            "purpose": request.purpose,
            "destination_id": destination.destination_id,
            "expires_at": expires_at,
        }

    for item in request.items:
        level = item.label.classification
        pairs = product(sorted(item.label.domains), sorted(item.label.categories))
        if level is Classification.INTERNAL:
            for pair in pairs:
                if pair not in standing:
                    standing.add(pair)
                    proposed.append(StandingGrant.model_validate(scope(*pair)))
        elif level is Classification.CONFIDENTIAL:
            for domain, category in pairs:
                reuse = next(
                    (
                        g
                        for g in sorted(exact, key=lambda grant: grant.grant_id)
                        if g.grant_id not in used
                        and g.content_digest == item.digest
                        and (g.domain, g.category) == (domain, category)
                    ),
                    None,
                )
                if reuse is not None:
                    used.add(reuse.grant_id)
                    continue
                grant = ExactGrant.model_validate(
                    {**scope(domain, category), "content_digest": item.digest}
                )
                proposed.append(grant)
    if not evaluate(request, registry, (*grants, *proposed), now).allowed:
        raise PolicyError("no set of grants can allow this disclosure")
    return tuple(proposed)
