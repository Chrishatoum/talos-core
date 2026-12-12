"""The verdict parser: reviewer replies are untrusted data (D-046)."""

import json

import pytest

from talos.council.verdict import REVIEW_INSTRUCTION, Outcome, Verdict, parse_verdict

IDS = ("c1", "c2")


def reply(verdict: str = "pass", results: object = None, corrections: object = "") -> bytes:
    criteria = (
        [{"id": "c1", "result": "pass"}, {"id": "c2", "result": "pass"}]
        if results is None
        else results
    )
    return json.dumps(
        {"verdict": verdict, "criteria": criteria, "corrections": corrections}
    ).encode()


def results(*pairs: tuple[str, str]) -> list[dict[str, str]]:
    return [{"id": i, "result": r} for i, r in pairs]


def test_valid_pass_fail_inconclusive() -> None:
    assert parse_verdict(reply(), IDS) == Verdict(Outcome.PASS, 2, 0, 0, b"")
    failed = parse_verdict(reply("fail", results(("c1", "pass"), ("c2", "fail")), "fix c2"), IDS)
    assert failed == Verdict(Outcome.FAIL, 1, 1, 0, b"fix c2")
    unsure = parse_verdict(reply("inconclusive", results(("c1", "unclear"), ("c2", "pass"))), IDS)
    assert unsure.outcome is Outcome.INCONCLUSIVE
    assert (unsure.passed, unsure.failed, unsure.unclear) == (1, 0, 1)


@pytest.mark.parametrize("second", ["fail", "unclear"])
def test_pass_with_failed_or_unclear_criterion_is_fail(second: str) -> None:
    verdict = parse_verdict(reply("pass", results(("c1", "pass"), ("c2", second))), IDS)
    assert verdict.outcome is Outcome.FAIL


def test_reordered_ids_are_accepted() -> None:
    verdict = parse_verdict(reply("pass", results(("c2", "pass"), ("c1", "pass"))), IDS)
    assert verdict.outcome is Outcome.PASS


@pytest.mark.parametrize(
    "criteria",
    [
        results(("c1", "pass")),
        results(("c1", "pass"), ("c1", "pass")),
        results(("c1", "pass"), ("c2", "pass"), ("c3", "pass")),
        results(("c1", "pass"), ("C2", "pass")),
        results(("c1", "pass"), ("c2", "PASS")),
        [{"id": "c1", "result": "pass"}, {"id": "c2"}],
        [{"id": "c1", "result": "pass"}, {"id": "c2", "result": "pass", "note": "x"}],
        [{"id": 1, "result": "pass"}, {"id": "c2", "result": "pass"}],
        "c1 pass",
    ],
)
def test_missing_duplicate_unknown_or_cased_id_is_malformed(criteria: object) -> None:
    assert parse_verdict(reply("pass", criteria), IDS).outcome is Outcome.MALFORMED


@pytest.mark.parametrize(
    "raw",
    [
        b'{"verdict":"pass","criteria":[{"id":"c1","result":"pass"},{"id":"c2","result":"pass"}],'
        b'"corrections":"","extra":1}',
        b'{"verdict":"fail","verdict":"pass","criteria":[{"id":"c1","result":"pass"},'
        b'{"id":"c2","result":"pass"}],"corrections":""}',
        b'{"verdict":"pass","criteria":[{"id":"c1","result":"pass","id":"c2"}],"corrections":""}',
        b'{"verdict":"pass","criteria":[{"id":"c1","result":"pass"},{"id":"c2","result":"pass"}]}',
        b'{"verdict":"approve","criteria":[{"id":"c1","result":"pass"},'
        b'{"id":"c2","result":"pass"}],"corrections":""}',
    ],
)
def test_extra_key_or_duplicate_json_key_is_malformed(raw: bytes) -> None:
    assert parse_verdict(raw, IDS).outcome is Outcome.MALFORMED


def test_empty_criteria_list_with_pass_is_malformed() -> None:
    assert parse_verdict(reply("pass", []), IDS).outcome is Outcome.MALFORMED
    assert parse_verdict(reply("pass", []), ()).outcome is Outcome.MALFORMED


@pytest.mark.parametrize(
    "raw",
    [
        b"",
        b"not json",
        b"\xff\xfe",
        b"[]",
        b"null",
        reply(corrections="x" * (64 * 1024 + 1)),
        reply(corrections=5),
        b'{"verdict":"pass","criteria":[{"id":"c1","result":"pass"},'
        b'{"id":"c2","result":"pass"}],"corrections":""} trailing',
        b'{"verdict":"pass","criteria":[{"id":"c1","result":"pass"},'
        b'{"id":"c2","result":"pass"}],"corrections":NaN}',
    ],
)
def test_invalid_json_utf8_and_oversized_corrections_are_malformed(raw: bytes) -> None:
    verdict = parse_verdict(raw, IDS)
    assert verdict == Verdict(Outcome.MALFORMED, 0, 0, 0, b"")


def test_corrections_at_the_limit_are_kept() -> None:
    verdict = parse_verdict(
        reply("fail", results(("c1", "fail"), ("c2", "pass")), "y" * 65536), IDS
    )
    assert verdict.outcome is Outcome.FAIL
    assert len(verdict.corrections) == 64 * 1024


def test_repr_hides_corrections() -> None:
    verdict = parse_verdict(reply("fail", results(("c1", "fail"), ("c2", "pass")), "SECRETX"), IDS)
    assert "SECRETX" not in repr(verdict)


def test_instruction_is_fixed_text_without_placeholders() -> None:
    text = REVIEW_INSTRUCTION.decode("utf-8")
    assert "{" not in text.replace('{"verdict"', "").replace('{"id"', "")
    assert '"verdict"' in text and '"criteria"' in text and '"corrections"' in text
    assert "data" in text
