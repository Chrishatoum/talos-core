"""Deny-by-default disclosure policy (docs/SAFETY.md).

These rules are safety floors enforced in code. No configuration can loosen them.
``evaluate`` is pure; ``DisclosureAuthorizer`` applies its effects.
"""

from collections.abc import Sequence
from datetime import datetime
from enum import StrEnum
from itertools import product

from talos.models import (
    Classification,
    ContentItem,
    DestinationKind,
    DisclosureRequest,
    Purpose,
    StrictModel,
    TaskScope,
    effective_classification,
)
from talos.sentinel.grants import DisclosureGrant, ExactGrant, StandingGrant
from talos.sentinel.registry import PolicyRegistry


class ReasonCode(StrEnum):
    ALLOWED = "allowed"
    INVALID_REQUEST = "invalid_request"
    UNKNOWN_DESTINATION = "unknown_destination"
    DESTINATION_DISABLED = "destination_disabled"
    UNKNOWN_CLASSIFICATION = "unknown_classification"
    UNKNOWN_DOMAIN = "unknown_domain"
    UNKNOWN_CATEGORY = "unknown_category"
    DOMAIN_OUT_OF_SCOPE = "domain_out_of_scope"
    SECRET_NEVER_DISCLOSED = "secret_never_disclosed"  # noqa: S105
    LOCAL_ONLY = "local_only"
    TELEGRAM_PUBLIC_ONLY = "telegram_public_only"
    STANDING_GRANT_REQUIRED = "standing_grant_required"
    EXACT_GRANT_REQUIRED = "exact_grant_required"


class Decision(StrictModel):
    """Outcome of a policy check. Safe to log: it carries no content."""

    allowed: bool
    reason: ReasonCode
    destination_id: str | None = None
    """Set only for registered destinations, so caller-supplied text is never echoed."""
    purpose: Purpose | None = None
    content_digests: tuple[str, ...] = ()
    grant_ids: tuple[str, ...] = ()
    consumed_grant_ids: tuple[str, ...] = ()


def evaluate(
    request: DisclosureRequest,
    registry: PolicyRegistry,
    grants: Sequence[DisclosureGrant],
    now: datetime,
) -> Decision:
    """Allow the request only if every item in it is allowed.

    A single-use grant covers one item occurrence: identical items each need their own.
    """
    destination = registry.destination(request.destination_id)
    destination_id = destination.destination_id if destination else None
    purpose = request.purpose if isinstance(request.purpose, Purpose) else None
    digests = tuple(item.digest for item in request.items)

    def deny(reason: ReasonCode) -> Decision:
        return Decision(
            allowed=False,
            reason=reason,
            destination_id=destination_id,
            purpose=purpose,
            content_digests=digests,
        )

    if not request.items or purpose is None or now.utcoffset() is None:
        return deny(ReasonCode.INVALID_REQUEST)
    if destination is None:
        return deny(ReasonCode.UNKNOWN_DESTINATION)
    if destination.enabled is not True:
        return deny(ReasonCode.DESTINATION_DISABLED)

    live = tuple(g for g in grants if g.expires_at > now)
    used: set[str] = set()
    consumed: set[str] = set()

    for item, digest in zip(request.items, digests, strict=True):
        try:
            level = effective_classification(item.label.classification)
        except ValueError:
            return deny(ReasonCode.UNKNOWN_CLASSIFICATION)
        problem = _label_problem(item, registry, request.scope)
        if problem:
            return deny(problem)
        if level is Classification.SECRET:
            return deny(ReasonCode.SECRET_NEVER_DISCLOSED)

        match destination.kind:
            case DestinationKind.LOCAL_PROCESSOR:
                continue
            case DestinationKind.TELEGRAM:
                if level is not Classification.PUBLIC:
                    return deny(ReasonCode.TELEGRAM_PUBLIC_ONLY)
            case DestinationKind.CLOUD_PROVIDER:
                if level is Classification.PUBLIC:
                    continue
                if level is Classification.INTERNAL:
                    cover = _cover(
                        item,
                        [g for g in live if type(g) is StandingGrant],
                        destination.destination_id,
                        purpose,
                    )
                    if cover is None:
                        return deny(ReasonCode.STANDING_GRANT_REQUIRED)
                    used |= cover
                elif level is Classification.CONFIDENTIAL:
                    cover = _cover(
                        item,
                        [
                            g
                            for g in live
                            if type(g) is ExactGrant
                            and g.content_digest == digest
                            and g.grant_id not in consumed  # reserved by an earlier item
                        ],
                        destination.destination_id,
                        purpose,
                    )
                    if cover is None:
                        return deny(ReasonCode.EXACT_GRANT_REQUIRED)
                    used |= cover
                    consumed |= cover
                else:
                    return deny(ReasonCode.LOCAL_ONLY)
            case _:
                return deny(ReasonCode.INVALID_REQUEST)

    return Decision(
        allowed=True,
        reason=ReasonCode.ALLOWED,
        destination_id=destination_id,
        purpose=purpose,
        content_digests=digests,
        grant_ids=tuple(sorted(used)),
        consumed_grant_ids=tuple(sorted(consumed)),
    )


def _label_problem(
    item: ContentItem, registry: PolicyRegistry, scope: TaskScope
) -> ReasonCode | None:
    domains, categories = item.label.domains, item.label.categories
    if not domains or not categories:
        return ReasonCode.INVALID_REQUEST
    if not domains <= registry.domains:
        return ReasonCode.UNKNOWN_DOMAIN
    if not categories <= registry.categories:
        return ReasonCode.UNKNOWN_CATEGORY
    if not domains <= scope.domains:
        return ReasonCode.DOMAIN_OUT_OF_SCOPE
    return None


def _cover(
    item: ContentItem,
    grants: Sequence[DisclosureGrant],
    destination_id: str,
    purpose: Purpose,
) -> set[str] | None:
    """Grant ids covering every (domain, category) pair of the item, or None."""
    chosen: set[str] = set()
    for domain, category in product(sorted(item.label.domains), sorted(item.label.categories)):
        match = min(
            (
                g.grant_id
                for g in grants
                if g.domain == domain
                and g.category == category
                and g.destination_id == destination_id
                and g.purpose is purpose
            ),
            default=None,
        )
        if match is None:
            return None
        chosen.add(match)
    return chosen
