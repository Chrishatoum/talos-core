import threading
from datetime import datetime

import pytest
from pydantic import ValidationError

from talos.errors import GrantError
from talos.models import Classification
from talos.sentinel.authorizer import DisclosureAuthorizer
from talos.sentinel.grants import Grants, StandingGrant
from talos.sentinel.policy import ReasonCode
from tests.builders import LATER, NOW, REGISTRY, exact, item, request, standing
from tests.memory_world import StoreFactory


def authorizer(store: Grants, now: datetime = NOW) -> DisclosureAuthorizer:
    return DisclosureAuthorizer(REGISTRY, store, clock=lambda: now)


@pytest.mark.parametrize("field", ["domain", "category", "destination_id"])
@pytest.mark.parametrize("value", ["*", "", "Any Thing"])
def test_grants_have_no_wildcards(field: str, value: str) -> None:
    with pytest.raises(ValidationError):
        standing(**{field: value})  # type: ignore[arg-type]


@pytest.mark.parametrize("field", ["domain", "category", "purpose", "destination_id", "expires_at"])
def test_standing_grant_requires_every_dimension(field: str) -> None:
    data = dict(standing())
    del data[field]
    with pytest.raises(ValidationError):
        StandingGrant.model_validate(data)


def test_grant_expiry_must_be_timezone_aware() -> None:
    with pytest.raises(ValidationError):
        standing(expires_at=datetime(2030, 1, 2))


@pytest.mark.parametrize("digest", ["", "abc", "Z" * 64])
def test_exact_grant_requires_a_sha256_digest(digest: str) -> None:
    with pytest.raises(ValidationError):
        exact(digest)


def test_store_accepts_only_disclosure_grants(new_store: StoreFactory) -> None:
    class ReviewApproval:
        grant_id = "r1"

    class Subclass(StandingGrant):
        pass

    store = new_store()
    for impostor in (ReviewApproval(), Subclass.model_validate(dict(standing())), "approved"):
        with pytest.raises(GrantError):
            store.add(impostor)  # type: ignore[arg-type]


def test_exact_grant_is_single_use(new_store: StoreFactory) -> None:
    content = item(Classification.CONFIDENTIAL)
    store = new_store()
    store.add(exact(content.digest))
    gate = authorizer(store)
    assert gate.authorize(request(content)).allowed
    assert gate.authorize(request(content)).reason is ReasonCode.EXACT_GRANT_REQUIRED


def test_standing_grant_is_reusable_until_expiry(new_store: StoreFactory) -> None:
    store = new_store()
    store.add(standing())
    assert authorizer(store).authorize(request(item())).allowed
    assert authorizer(store).authorize(request(item())).allowed
    assert not authorizer(store, now=LATER).authorize(request(item())).allowed


def test_denied_request_does_not_consume_grants(new_store: StoreFactory) -> None:
    approved = item(Classification.CONFIDENTIAL)
    blocked = item(Classification.RESTRICTED, content=b"blocked")
    store = new_store()
    store.add(exact(approved.digest))
    gate = authorizer(store)
    assert not gate.authorize(request(approved, blocked)).allowed
    assert gate.authorize(request(approved)).allowed


def test_revocation_fails_closed_on_the_next_transfer(new_store: StoreFactory) -> None:
    store = new_store()
    store.add(standing())
    gate = authorizer(store)
    assert gate.authorize(request(item())).allowed
    store.revoke("s1")
    assert not gate.authorize(request(item())).allowed


@pytest.mark.parametrize("spent_by", ["revoke", "consume"])
def test_spent_grant_ids_cannot_be_reused(spent_by: str, new_store: StoreFactory) -> None:
    content = item(Classification.CONFIDENTIAL)
    store = new_store()
    store.add(exact(content.digest))
    if spent_by == "revoke":
        store.revoke("e1")
    else:
        authorizer(store).authorize(request(content))
    with pytest.raises(GrantError):
        store.add(exact(content.digest))


def test_revoking_an_unknown_grant_is_an_error(new_store: StoreFactory) -> None:
    with pytest.raises(GrantError):
        new_store().revoke("nope")


def test_new_store_holds_no_grants(new_store: StoreFactory) -> None:
    assert new_store().usable() == ()


def test_concurrent_requests_cannot_double_spend(new_store: StoreFactory) -> None:
    content = item(Classification.CONFIDENTIAL)
    for _ in range(20):
        store = new_store()
        store.add(exact(content.digest))
        gate = authorizer(store)
        barrier = threading.Barrier(8)
        results: list[bool] = []

        def attempt() -> None:
            barrier.wait()  # noqa: B023
            results.append(gate.authorize(request(content)).allowed)  # noqa: B023

        threads = [threading.Thread(target=attempt) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        assert results.count(True) == 1


def test_single_use_grant_covers_only_one_item_in_a_batch(new_store: StoreFactory) -> None:
    content = item(Classification.CONFIDENTIAL)
    store = new_store()
    store.add(exact(content.digest))
    gate = authorizer(store)
    decision = gate.authorize(request(content, content))
    assert decision.reason is ReasonCode.EXACT_GRANT_REQUIRED
    assert decision.consumed_grant_ids == ()
    assert gate.authorize(request(content)).allowed


def test_each_identical_item_spends_its_own_grant(new_store: StoreFactory) -> None:
    content = item(Classification.CONFIDENTIAL)
    store = new_store()
    for grant_id in ("e1", "e2", "e3"):
        store.add(exact(content.digest, grant_id=grant_id))
    decision = authorizer(store).authorize(request(content, content))
    assert decision.allowed
    assert decision.consumed_grant_ids == ("e1", "e2")
    assert [grant.grant_id for grant in store.usable()] == ["e3"]


def test_reservation_applies_to_every_domain_and_category_pair(new_store: StoreFactory) -> None:
    content = item(Classification.CONFIDENTIAL, categories=("deadlines", "contacts"))
    store = new_store()
    for grant_id, category in (("e1", "deadlines"), ("e2", "contacts"), ("e3", "deadlines")):
        store.add(exact(content.digest, grant_id=grant_id, category=category))
    gate = authorizer(store)
    assert not gate.authorize(request(content, content)).allowed
    store.add(exact(content.digest, grant_id="e4", category="contacts"))
    assert gate.authorize(request(content, content)).allowed
    assert store.usable() == ()


def test_standing_grant_covers_every_matching_item_in_a_batch(new_store: StoreFactory) -> None:
    store = new_store()
    store.add(standing())
    assert authorizer(store).authorize(request(item(), item())).allowed


def test_revoke_all(new_store: StoreFactory) -> None:
    content = item(Classification.CONFIDENTIAL)
    store = new_store()
    store.add(standing())
    store.add(exact(content.digest))
    assert store.revoke_all() == 2
    assert store.usable() == ()
    assert store.revoke_all() == 0
    with pytest.raises(GrantError):
        store.add(standing())
    assert not authorizer(store).authorize(request(item())).allowed


def test_consume_is_all_or_nothing(new_store: StoreFactory) -> None:
    content = item(Classification.CONFIDENTIAL)
    store = new_store()
    store.add(exact(content.digest))
    with pytest.raises(GrantError):
        store.consume(["e1", "nope"])
    assert [g.grant_id for g in store.usable()] == ["e1"]
    with pytest.raises(GrantError):
        store.consume(["e1", "e1"])
    assert [g.grant_id for g in store.usable()] == ["e1"]
