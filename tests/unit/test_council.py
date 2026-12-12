"""Council: review levels, criterion ids and structure checks. Pure functions."""

import json

import pytest
from pydantic import ValidationError

from talos.council.checks import StructureChecks, decode_checks, encode_checks, run_checks
from talos.council.criteria import MAX_CRITERIA, criterion_ids, encode_criteria
from talos.council.levels import ReviewLevel, effective_level
from talos.errors import StateError

L = ReviewLevel


@pytest.mark.parametrize(
    ("task", "goal", "consequential", "expected"),
    [
        (None, None, False, L.NONE),
        (None, L.CHECKS, False, L.CHECKS),
        (L.INDEPENDENT, L.CHECKS, False, L.INDEPENDENT),
        (L.NONE, L.INDEPENDENT, False, L.NONE),
        (L.NONE, None, True, L.INDEPENDENT_AND_OWNER),
        (None, L.NONE, True, L.INDEPENDENT_AND_OWNER),
        (L.INDEPENDENT, None, True, L.INDEPENDENT_AND_OWNER),
    ],
)
def test_level_precedence_and_consequential(
    task: ReviewLevel | None, goal: ReviewLevel | None, consequential: bool, expected: ReviewLevel
) -> None:
    assert effective_level(task, goal, consequential) is expected


def test_criteria_ids_are_positional_and_encoding_is_canonical() -> None:
    assert criterion_ids(3) == ("c1", "c2", "c3")
    assert criterion_ids(0) == ()
    encoded = encode_criteria((b"a", b"b"))
    assert encoded == b'{"criteria":[{"id":"c1","text":"a"},{"id":"c2","text":"b"}]}'
    assert encode_criteria((b"a", b"b")) == encoded
    assert json.loads(encode_criteria(("é".encode(),)))["criteria"][0]["text"] == "é"
    assert encode_criteria(()) == b'{"criteria":[]}'
    assert MAX_CRITERIA == 50


TEXT = StructureChecks(max_bytes=40, headings=("# Summary", "## Risks"))
JSON = StructureChecks(format="json", json_fields=("title", "items"))


@pytest.mark.parametrize(
    ("spec", "draft", "passes"),
    [
        (None, b"", False),
        (None, b"\xff\xfe", False),
        (None, b"anything", True),
        (StructureChecks(max_bytes=3), b"four", False),
        (StructureChecks(max_bytes=4), b"four", True),
        (TEXT, b"# Summary\nok\n", False),
        (TEXT, b"# Summary\n## Risks\n", True),
        (TEXT, b"# Summary here\n## Risks\n", True),
        (TEXT, b"# Summaryx\n## Risks\n", False),
        (TEXT, b"text # Summary\n## Risks\n", False),
        (JSON, b"[1, 2]", False),
        (JSON, b'{"title": 1}', False),
        (JSON, b'{"title": 1, "items": []}', True),
        (JSON, b"{not json", False),
    ],
)
def test_each_check_kind(spec: StructureChecks | None, draft: bytes, passes: bool) -> None:
    assert run_checks(spec, draft) is passes


def test_checks_spec_round_trip_and_bad_stored_spec() -> None:
    for spec in (TEXT, JSON, StructureChecks()):
        assert decode_checks(encode_checks(spec)) == spec
    assert encode_checks(TEXT) == encode_checks(TEXT)
    for bad in (b"", b"{", b'{"format": "yaml"}', b"\xff"):
        with pytest.raises(StateError):
            decode_checks(bad)


@pytest.mark.parametrize(
    "fields",
    [
        {"max_bytes": 0},
        {"max_bytes": 1024 * 1024 + 1},
        {"headings": ("Summary",)},
        {"headings": ("# a\nb",)},
        {"headings": tuple(f"# h{i}" for i in range(21))},
        {"json_fields": ("title",)},
        {"format": "json", "json_fields": tuple(f"f{i}" for i in range(21))},
    ],
)
def test_invalid_specs_are_refused(fields: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        StructureChecks.model_validate(fields)
