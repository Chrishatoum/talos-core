"""The grants a disclosure needs: exactly enough for the authorizer to allow it (D-056)."""

import random
from datetime import timedelta

import pytest

from talos.errors import PolicyError
from talos.models import Classification, DisclosureRequest, Purpose, TaskScope
from talos.sentinel.grants import ExactGrant, StandingGrant
from talos.sentinel.policy import evaluate
from talos.sentinel.required import required_grants
from tests.builders import CLOUD, LOCAL, NOW, REGISTRY, item, standing

C = Classification
EXPIRES = NOW + timedelta(hours=24)
DOMAINS = ("university", "career")
CATEGORIES = ("deadlines", "contacts")


def request(*items, destination: str = CLOUD.destination_id) -> DisclosureRequest:  # type: ignore[no-untyped-def]
    return DisclosureRequest(
        items=tuple(items),
        destination_id=destination,
        purpose=Purpose.EXECUTION,
        scope=TaskScope(domains=frozenset(DOMAINS)),
    )


def synthetic(rng: random.Random) -> DisclosureRequest:
    shared = rng.choice([b"same", b"other"])
    items = []
    for _ in range(rng.randint(1, 5)):
        level = rng.choice([C.PUBLIC, C.INTERNAL, C.CONFIDENTIAL])
        domains = tuple(rng.sample(DOMAINS, rng.randint(1, 2)))
        categories = tuple(rng.sample(CATEGORIES, rng.randint(1, 2)))
        content = shared if rng.random() < 0.5 else bytes([rng.randrange(256)]) * 3
        items.append(item(level, content, domains, categories))
    return request(*items)


@pytest.mark.parametrize("seed", range(60))
def test_required_grants_make_the_authorizer_allow(seed: int) -> None:
    rng = random.Random(seed)  # noqa: S311 - reproducible synthetic cases, not security
    asked = synthetic(rng)
    existing = []
    if rng.random() < 0.5:
        existing.append(standing(grant_id="old", expires_at=EXPIRES))
    proposed = required_grants(asked, REGISTRY, existing, NOW, EXPIRES, f"r{seed}")
    assert all(g.expires_at == EXPIRES for g in proposed)
    assert len({g.grant_id for g in proposed}) == len(proposed)
    assert evaluate(asked, REGISTRY, (*existing, *proposed), NOW).allowed
    for left_out in proposed:
        fewer = [g for g in proposed if g is not left_out]
        assert not evaluate(asked, REGISTRY, (*existing, *fewer), NOW).allowed


def test_standing_for_internal_and_exact_per_confidential_occurrence() -> None:
    secret_ish = item(C.CONFIDENTIAL, b"same bytes")
    asked = request(item(C.INTERNAL), secret_ish, secret_ish, item(C.PUBLIC))
    proposed = required_grants(asked, REGISTRY, (), NOW, EXPIRES, "p")
    assert sorted(type(g).__name__ for g in proposed) == [
        "ExactGrant",
        "ExactGrant",
        "StandingGrant",
    ]
    exact = [g for g in proposed if isinstance(g, ExactGrant)]
    assert {g.content_digest for g in exact} == {asked.items[1].digest}


def test_an_allowed_request_needs_nothing() -> None:
    asked = request(item(C.PUBLIC))
    assert required_grants(asked, REGISTRY, (), NOW, EXPIRES, "p") == ()
    local = request(item(C.RESTRICTED), destination=LOCAL.destination_id)
    assert required_grants(local, REGISTRY, (), NOW, EXPIRES, "p") == ()


def test_expired_grants_do_not_count() -> None:
    old = standing(grant_id="old", expires_at=NOW)
    proposed = required_grants(request(item(C.INTERNAL)), REGISTRY, (old,), NOW, EXPIRES, "p")
    assert [type(g) for g in proposed] == [StandingGrant]


@pytest.mark.parametrize("level", [C.RESTRICTED, C.SECRET, None])
def test_no_grant_can_send_restricted_secret_or_unlabelled_to_cloud(
    level: Classification | None,
) -> None:
    with pytest.raises(PolicyError):
        required_grants(request(item(level)), REGISTRY, (), NOW, EXPIRES, "p")


def test_unknown_destination_and_out_of_scope_are_refused() -> None:
    with pytest.raises(PolicyError):
        required_grants(request(item(), destination="nowhere"), REGISTRY, (), NOW, EXPIRES, "p")
    with pytest.raises(PolicyError):
        required_grants(
            request(item(C.INTERNAL, domains=("finance",))), REGISTRY, (), NOW, EXPIRES, "p"
        )
