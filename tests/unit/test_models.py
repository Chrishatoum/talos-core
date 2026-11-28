import hashlib

import pytest
from pydantic import ValidationError

from talos.models import Classification, ContentItem, ContentLabel, derive_label
from tests.builders import item, label


def test_classification_is_a_closed_set() -> None:
    assert [c.value for c in Classification] == [
        "public",
        "internal",
        "confidential",
        "restricted",
        "secret",
    ]


@pytest.mark.parametrize("bad", ["top-secret", "PUBLIC", "", "public", 0])
def test_label_rejects_anything_but_the_enum(bad: object) -> None:
    with pytest.raises(ValidationError):
        ContentLabel.model_validate(
            {"classification": bad, "domains": frozenset({"x"}), "categories": frozenset({"y"})}
        )


@pytest.mark.parametrize("field", ["domains", "categories"])
def test_label_requires_domain_and_category(field: str) -> None:
    data = {"domains": frozenset({"x"}), "categories": frozenset({"y"}), field: frozenset()}
    with pytest.raises(ValidationError):
        ContentLabel.model_validate(data)


def test_digest_is_computed_from_the_content() -> None:
    assert item(content=b"abc").digest == hashlib.sha256(b"abc").hexdigest()


def test_digest_cannot_be_supplied() -> None:
    with pytest.raises(ValidationError):
        ContentItem.model_validate({"label": label(), "content": b"a", "digest": "0" * 64})


def test_content_never_appears_in_repr_or_dumps() -> None:
    secretive = item(content=b"CANARY-PAYLOAD")
    assert "CANARY" not in repr(secretive)
    assert "CANARY" not in str(secretive)
    assert "CANARY" not in secretive.model_dump_json()


def test_validation_errors_do_not_echo_content() -> None:
    with pytest.raises(ValidationError) as caught:
        ContentItem.model_validate({"label": label(), "content": "CANARY-PAYLOAD"})
    assert "CANARY" not in str(caught.value)


def test_items_are_immutable() -> None:
    with pytest.raises(ValidationError):
        item().content = b"changed"  # type: ignore[misc]


@pytest.mark.parametrize(
    ("levels", "expected"),
    [
        ((Classification.PUBLIC, Classification.INTERNAL), Classification.INTERNAL),
        ((Classification.SECRET, Classification.PUBLIC), Classification.SECRET),
        ((Classification.CONFIDENTIAL, None), Classification.RESTRICTED),
        ((None,), Classification.RESTRICTED),
        ((Classification.PUBLIC,), Classification.PUBLIC),
    ],
)
def test_derived_label_takes_highest_sensitivity(
    levels: tuple[Classification | None, ...], expected: Classification
) -> None:
    assert derive_label([label(level) for level in levels]).classification is expected


def test_derived_label_keeps_every_domain_and_category() -> None:
    derived = derive_label(
        [label(domains=("university",)), label(domains=("career",), categories=("contacts",))]
    )
    assert derived.domains == {"university", "career"}
    assert derived.categories == {"deadlines", "contacts"}


def test_derivation_from_nothing_is_an_error() -> None:
    with pytest.raises(ValueError, match="at least one"):
        derive_label([])


def test_derivation_rejects_a_forged_classification() -> None:
    forged = label().model_copy(update={"classification": "bogus"})
    with pytest.raises(ValueError, match="unknown classification"):
        derive_label([forged])
