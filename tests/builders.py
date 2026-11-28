"""Synthetic builders shared by tests."""

from datetime import UTC, datetime, timedelta

from talos.models import (
    Classification,
    ContentItem,
    ContentLabel,
    Destination,
    DestinationKind,
    DisclosureRequest,
    Purpose,
    TaskScope,
)
from talos.sentinel.grants import ExactGrant, StandingGrant
from talos.sentinel.registry import PolicyRegistry

NOW = datetime(2030, 1, 1, tzinfo=UTC)
LATER = NOW + timedelta(hours=1)

LOCAL = Destination(destination_id="fake-local", kind=DestinationKind.LOCAL_PROCESSOR, vendor="a")
CLOUD = Destination(destination_id="fake-cloud", kind=DestinationKind.CLOUD_PROVIDER, vendor="b")
CLOUD_2 = Destination(
    destination_id="fake-cloud-2", kind=DestinationKind.CLOUD_PROVIDER, vendor="c"
)
TELEGRAM = Destination(destination_id="fake-telegram", kind=DestinationKind.TELEGRAM, vendor="t")
DISABLED = Destination(
    destination_id="fake-disabled",
    kind=DestinationKind.CLOUD_PROVIDER,
    vendor="d",
    enabled=False,
)

REGISTRY = PolicyRegistry(
    domains=frozenset({"university", "career", "finance"}),
    categories=frozenset({"deadlines", "contacts", "budget"}),
    destinations=(LOCAL, CLOUD, CLOUD_2, TELEGRAM, DISABLED),
)


def label(
    classification: Classification | None = Classification.INTERNAL,
    domains: tuple[str, ...] = ("university",),
    categories: tuple[str, ...] = ("deadlines",),
) -> ContentLabel:
    return ContentLabel(
        classification=classification,
        domains=frozenset(domains),
        categories=frozenset(categories),
    )


def item(
    classification: Classification | None = Classification.INTERNAL,
    content: bytes = b"synthetic",
    domains: tuple[str, ...] = ("university",),
    categories: tuple[str, ...] = ("deadlines",),
) -> ContentItem:
    return ContentItem(label=label(classification, domains, categories), content=content)


def request(
    *items: ContentItem,
    to: str = CLOUD.destination_id,
    purpose: Purpose = Purpose.EXECUTION,
    scope: tuple[str, ...] = ("university",),
) -> DisclosureRequest:
    return DisclosureRequest(
        items=items,
        destination_id=to,
        purpose=purpose,
        scope=TaskScope(domains=frozenset(scope)),
    )


def standing(
    grant_id: str = "s1",
    domain: str = "university",
    category: str = "deadlines",
    purpose: Purpose = Purpose.EXECUTION,
    destination_id: str = CLOUD.destination_id,
    expires_at: datetime = LATER,
) -> StandingGrant:
    return StandingGrant(
        grant_id=grant_id,
        domain=domain,
        category=category,
        purpose=purpose,
        destination_id=destination_id,
        expires_at=expires_at,
    )


def exact(
    digest: str,
    grant_id: str = "e1",
    domain: str = "university",
    category: str = "deadlines",
    purpose: Purpose = Purpose.EXECUTION,
    destination_id: str = CLOUD.destination_id,
    expires_at: datetime = LATER,
) -> ExactGrant:
    return ExactGrant(
        grant_id=grant_id,
        domain=domain,
        category=category,
        purpose=purpose,
        destination_id=destination_id,
        expires_at=expires_at,
        content_digest=digest,
    )
