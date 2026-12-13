"""Showing untrusted draft bytes on the owner's terminal (D-051).

Every C0 control except newline and tab, every C1 control, DEL and every byte that is not
UTF-8 prints as ``\\xNN``, so a draft cannot move the cursor, change colours or rewrite the
screen. Backslashes are printed as they are; ``--output`` gives the exact bytes.
"""

import difflib

_KEPT = {"\n", "\t"}


def _visible(character: str) -> str:
    code = ord(character)
    if character in _KEPT:
        return character
    if code < 0x20 or code == 0x7F or 0x80 <= code < 0xA0:
        return f"\\x{code:02x}"
    return character


def sanitize(data: bytes) -> str:
    text = data.decode("utf-8", errors="backslashreplace")
    return "".join(_visible(c) for c in text)


def version_diff(old: bytes | None, new: bytes, old_name: str, new_name: str) -> str:
    """A unified diff of two versions, sanitized; ``old`` is ``None`` for a first version."""
    before = sanitize(old or b"").splitlines(keepends=True)
    after = sanitize(new).splitlines(keepends=True)
    lines = difflib.unified_diff(before, after, fromfile=old_name, tofile=new_name)
    return "".join(line if line.endswith("\n") else line + "\n" for line in lines)
