"""Decision matrix for the Sentinel policy engine (docs/SAFETY.md)."""

from datetime import datetime, timedelta

import pytest
from pydantic import ValidationError

from talos.models import (
    Classification,
    ContentItem,
    ContentLabel,
    Destination,
    DestinationKind,
    DisclosureRequest,
    Purpose,
)
from talos.sentinel.policy import ReasonCode, evaluate
from talos.sentinel.registry import PolicyRegistry
from tests.builders import (
    CLOUD,
    CLOUD_2,
    DISABLED,
    LOCAL,
    NOW,
    REGISTRY,
    TELEGRAM,
    exact,
    item,
    request,
    standing,
)

C = Classification
ALL_LEVELS = [*Classification, None]

# (classification, destination) -> allowed when no grant exists
NO_GRANT_ALLOWED = {
    (C.PUBLIC, LOCAL),
    (C.INTERNAL, LOCAL),
    (C.CONFIDENTIAL, LOCAL),
    (C.RESTRICTED, LOCAL),
    (None, LOCAL),
    (C.PUBLIC, CLOUD),
    (C.PUBLIC, TELEGRAM),
}


@pytest.mark.parametrize("destination", [LOCAL, CLOUD, TELEGRAM], ids=lambda d: d.destination_id)
@pytest.mark.parametrize("level", ALL_LEVELS, ids=str)
def test_matrix_without_grants(level: Classification | None, destination: Destination) -> None:
    decision = evaluate(request(item(level), to=destination.destination_id), REGISTRY, (), NOW)
    assert decision.allowed is ((level, destination) in NO_GRANT_ALLOWED)


@pytest.mark.parametrize("level", [C.RESTRICTED, C.SECRET, None], ids=str)
@pytest.mark.parametrize("destination", [CLOUD, TELEGRAM], ids=lambda d: d.destination_id)
def test_no_grant_overrides_restricted_or_secret(
    level: Classification | None, destination: Destination
) -> None:
    content = item(level)
    grants = (
        standing(destination_id=destination.destination_id),
        exact(content.digest, destination_id=destination.destination_id),
    )
    decision = evaluate(request(content, to=destination.destination_id), REGISTRY, grants, NOW)
    assert not decision.allowed


def test_secret_is_denied_even_locally() -> None:
    decision = evaluate(request(item(C.SECRET), to=LOCAL.destination_id), REGISTRY, (), NOW)
    assert decision.reason is ReasonCode.SECRET_NEVER_DISCLOSED


@pytest.mark.parametrize("level", [C.INTERNAL, C.CONFIDENTIAL], ids=str)
def test_telegram_ignores_grants(level: Classification) -> None:
    content = item(level)
    grants = (
        standing(destination_id=TELEGRAM.destination_id),
        exact(content.digest, destination_id=TELEGRAM.destination_id),
    )
    decision = evaluate(request(content, to=TELEGRAM.destination_id), REGISTRY, grants, NOW)
    assert decision.reason is ReasonCode.TELEGRAM_PUBLIC_ONLY


def test_internal_allowed_by_matching_standing_grant() -> None:
    decision = evaluate(request(item()), REGISTRY, (standing(),), NOW)
    assert decision.allowed
    assert decision.grant_ids == ("s1",)
    assert decision.consumed_grant_ids == ()


@pytest.mark.parametrize(
    "grant",
    [
        standing(domain="career"),
        standing(category="contacts"),
        standing(purpose=Purpose.REVIEW),
        standing(destination_id=CLOUD_2.destination_id),
        standing(expires_at=NOW),
        standing(expires_at=NOW - timedelta(seconds=1)),
    ],
    ids=["domain", "category", "purpose", "destination", "expires-now", "expired"],
)
def test_standing_grant_must_match_every_dimension(grant: object) -> None:
    decision = evaluate(request(item()), REGISTRY, (grant,), NOW)  # type: ignore[arg-type]
    assert decision.reason is ReasonCode.STANDING_GRANT_REQUIRED


def test_every_domain_category_pair_needs_cover() -> None:
    content = item(categories=("deadlines", "contacts"))
    partial = evaluate(request(content), REGISTRY, (standing(),), NOW)
    full = evaluate(
        request(content),
        REGISTRY,
        (standing(), standing("s2", category="contacts")),
        NOW,
    )
    assert not partial.allowed
    assert full.allowed
    assert full.grant_ids == ("s1", "s2")


def test_standing_grant_never_covers_confidential() -> None:
    decision = evaluate(request(item(C.CONFIDENTIAL)), REGISTRY, (standing(),), NOW)
    assert decision.reason is ReasonCode.EXACT_GRANT_REQUIRED


def test_exact_grant_does_not_act_as_standing_grant() -> None:
    content = item(C.INTERNAL)
    decision = evaluate(request(content), REGISTRY, (exact(content.digest),), NOW)
    assert decision.reason is ReasonCode.STANDING_GRANT_REQUIRED


def test_confidential_allowed_by_matching_exact_grant() -> None:
    content = item(C.CONFIDENTIAL)
    decision = evaluate(request(content), REGISTRY, (exact(content.digest),), NOW)
    assert decision.allowed
    assert decision.consumed_grant_ids == ("e1",)


def test_altered_content_invalidates_exact_grant() -> None:
    approved = item(C.CONFIDENTIAL, content=b"approved text")
    altered = item(C.CONFIDENTIAL, content=b"approved text.")
    decision = evaluate(request(altered), REGISTRY, (exact(approved.digest),), NOW)
    assert decision.reason is ReasonCode.EXACT_GRANT_REQUIRED


@pytest.mark.parametrize(
    "changes",
    [
        {"domain": "career"},
        {"category": "contacts"},
        {"purpose": Purpose.REVIEW},
        {"destination_id": CLOUD_2.destination_id},
        {"expires_at": NOW},
    ],
    ids=lambda c: next(iter(c)),
)
def test_exact_grant_must_match_every_dimension(changes: dict[str, object]) -> None:
    content = item(C.CONFIDENTIAL)
    grant = exact(content.digest, **changes)  # type: ignore[arg-type]
    assert not evaluate(request(content), REGISTRY, (grant,), NOW).allowed


def test_review_and_fallback_destinations_need_their_own_grant() -> None:
    grants = (standing(),)
    review = request(item(), purpose=Purpose.REVIEW)
    fallback = request(item(), to=CLOUD_2.destination_id)
    assert not evaluate(review, REGISTRY, grants, NOW).allowed
    assert not evaluate(fallback, REGISTRY, grants, NOW).allowed


def test_one_denied_item_denies_the_whole_request() -> None:
    decision = evaluate(
        request(item(C.PUBLIC), item(C.RESTRICTED, content=b"other")), REGISTRY, (), NOW
    )
    assert decision.reason is ReasonCode.LOCAL_ONLY
    assert decision.grant_ids == ()


@pytest.mark.parametrize(
    ("content", "scope", "reason"),
    [
        (item(C.PUBLIC, domains=("finance",)), ("university",), ReasonCode.DOMAIN_OUT_OF_SCOPE),
        (
            item(C.PUBLIC, domains=("university", "finance")),
            ("university",),
            ReasonCode.DOMAIN_OUT_OF_SCOPE,
        ),
        (item(C.PUBLIC), (), ReasonCode.DOMAIN_OUT_OF_SCOPE),
        (item(C.PUBLIC, domains=("unheard-of",)), ("unheard-of",), ReasonCode.UNKNOWN_DOMAIN),
        (item(C.PUBLIC, categories=("unheard-of",)), ("university",), ReasonCode.UNKNOWN_CATEGORY),
    ],
)
@pytest.mark.parametrize("destination", [LOCAL, CLOUD], ids=lambda d: d.destination_id)
def test_domain_and_category_checks_apply_everywhere(
    content: ContentItem, scope: tuple[str, ...], reason: ReasonCode, destination: Destination
) -> None:
    decision = evaluate(
        request(content, to=destination.destination_id, scope=scope), REGISTRY, (), NOW
    )
    assert decision.reason is reason


def test_unknown_destination_is_denied_and_not_echoed() -> None:
    decision = evaluate(request(item(C.PUBLIC), to="CANARY-dest"), REGISTRY, (), NOW)
    assert decision.reason is ReasonCode.UNKNOWN_DESTINATION
    assert "CANARY" not in decision.model_dump_json()


def test_disabled_destination_is_denied() -> None:
    decision = evaluate(request(item(C.PUBLIC), to=DISABLED.destination_id), REGISTRY, (), NOW)
    assert decision.reason is ReasonCode.DESTINATION_DISABLED


def test_empty_request_is_denied() -> None:
    forged = DisclosureRequest.model_construct(**{**dict(request(item(C.PUBLIC))), "items": ()})
    assert evaluate(forged, REGISTRY, (), NOW).reason is ReasonCode.INVALID_REQUEST
    with pytest.raises(ValidationError):
        request()


def test_forged_classification_is_denied_even_locally() -> None:
    bad_label = ContentLabel.model_construct(
        classification="public",  # type: ignore[arg-type]
        domains=frozenset({"university"}),
        categories=frozenset({"deadlines"}),
    )
    forged = ContentItem.model_construct(label=bad_label, content=b"x")
    base = request(item(C.PUBLIC), to=LOCAL.destination_id)
    forged_request = DisclosureRequest.model_construct(**{**dict(base), "items": (forged,)})
    decision = evaluate(forged_request, REGISTRY, (), NOW)
    assert decision.reason is ReasonCode.UNKNOWN_CLASSIFICATION


@pytest.mark.parametrize("field", ["domains", "categories"])
def test_forged_empty_label_set_is_denied(field: str) -> None:
    fields = {**dict(item(C.PUBLIC).label), field: frozenset()}
    forged = ContentItem.model_construct(label=ContentLabel.model_construct(**fields), content=b"x")
    base = request(item(C.PUBLIC))
    forged_request = DisclosureRequest.model_construct(**{**dict(base), "items": (forged,)})
    assert evaluate(forged_request, REGISTRY, (), NOW).reason is ReasonCode.INVALID_REQUEST


def test_forged_purpose_is_denied() -> None:
    forged = DisclosureRequest.model_construct(
        **{**dict(request(item(C.PUBLIC))), "purpose": "exfiltrate"}
    )
    assert evaluate(forged, REGISTRY, (), NOW).reason is ReasonCode.INVALID_REQUEST


def test_naive_clock_is_denied() -> None:
    naive = datetime(2030, 1, 1)
    decision = evaluate(request(item(C.PUBLIC)), REGISTRY, (), naive)
    assert decision.reason is ReasonCode.INVALID_REQUEST


def test_decision_is_safe_to_log() -> None:
    content = item(C.RESTRICTED, content=b"CANARY-PAYLOAD")
    decision = evaluate(request(content), REGISTRY, (), NOW)
    assert "CANARY" not in repr(decision) + decision.model_dump_json()
    assert decision.content_digests == (content.digest,)


def test_registry_rejects_duplicate_destinations() -> None:
    with pytest.raises(ValidationError):
        PolicyRegistry(domains=frozenset(), categories=frozenset(), destinations=(LOCAL, LOCAL))


@pytest.mark.parametrize("name", ["*", "Finance", "a b", "", "x" * 65])
def test_registry_rejects_malformed_names(name: str) -> None:
    with pytest.raises(ValidationError):
        PolicyRegistry(domains=frozenset({name}), categories=frozenset(), destinations=())


def test_empty_registry_denies_everything() -> None:
    empty = PolicyRegistry(domains=frozenset(), categories=frozenset(), destinations=())
    assert not evaluate(request(item(C.PUBLIC)), empty, (), NOW).allowed


def test_destination_kind_is_a_closed_set() -> None:
    with pytest.raises(ValidationError):
        Destination.model_validate({"destination_id": "x", "kind": "hybrid", "vendor": "v"})
    assert len(DestinationKind) == 3
