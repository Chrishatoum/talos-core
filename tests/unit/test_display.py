"""Untrusted draft bytes are shown with terminal controls neutralized (D-051)."""

from talos.gate.display import sanitize, version_diff


def test_sanitize_neutralizes_controls_and_invalid_utf8() -> None:
    assert sanitize(b"a\x1b[31mb\x07\x9b\xffc\n\t") == "a\\x1b[31mb\\x07\\x9b\\xffc\n\t"
    assert sanitize("x\u009by\x7f\r".encode()) == "x\\x9by\\x7f\\x0d"
    assert sanitize("café ✓\n".encode()) == "café ✓\n"


def test_diff_marks_changes_and_is_sanitized() -> None:
    diff = version_diff(b"one\ntwo\n", b"one\nt\x1bwo\n", "v1", "v2")
    assert diff.splitlines()[:2] == ["--- v1", "+++ v2"]
    assert "-two" in diff
    assert "+t\\x1bwo" in diff
    assert "\x1b" not in diff


def test_diff_from_nothing_shows_every_line_added() -> None:
    diff = version_diff(None, b"first\n", "(none)", "v1")
    assert "+first" in diff


def test_identical_versions_have_an_empty_diff() -> None:
    assert version_diff(b"same\n", b"same\n", "v1", "v2") == ""
