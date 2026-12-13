"""Gate rules: who waits for the owner, request lifetimes and confirmation codes (D-051)."""

from datetime import timedelta

import pytest

from talos.gate.requests import (
    DEFAULT_GRANT_HOURS,
    MAX_GRANT_HOURS,
    REQUEST_TTL,
    WAITING_FOR_OWNER,
    code_matches,
    confirmation_code,
)
from tests.privacy.test_boundaries import importers_of, package

DIGEST = "0123456789abcdef" * 4


def test_constants_match_the_owner_decisions() -> None:
    assert REQUEST_TTL == timedelta(hours=24)
    assert (DEFAULT_GRANT_HOURS, MAX_GRANT_HOURS) == (24, 720)
    assert WAITING_FOR_OWNER == {
        "awaiting_owner",
        "review_failed",
        "review_inconclusive",
        "review_incomplete",
    }


def test_code_is_twelve_hex_and_matching_is_exact() -> None:
    code = confirmation_code(DIGEST)
    assert code == "0123456789ab"
    assert code_matches(DIGEST, code)
    for wrong in ("0123456789AB", "0123456789a", "0123456789abc", "", "x" * 12, "123456789abc"):
        assert not code_matches(DIGEST, wrong)


def test_confirmation_code_needs_a_digest() -> None:
    with pytest.raises(ValueError):
        confirmation_code("not a digest")


def test_gate_rules_import_nothing_from_memory() -> None:
    sources = [(n, t) for n, t in package("gate") if n in ("requests.py", "display.py")]
    assert len(sources) == 2
    assert importers_of(sources, ("talos.memory", "talos.nexus", "talos.forge")) == set()
