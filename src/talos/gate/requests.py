"""Owner-approval rules shared by every interface (D-051, D-055, D-057).

Pure functions and constants: which drafts wait for the owner, how long a presentation and a
proposed grant last, and the confirmation code an approval must repeat.
"""

import hmac
import re
from datetime import timedelta

WAITING_FOR_OWNER = frozenset(
    {"awaiting_owner", "review_failed", "review_inconclusive", "review_incomplete"}
)
"""Acceptance values of a draft that waits for the owner's decision."""

OVERRIDDEN = frozenset({"review_failed", "review_inconclusive", "review_incomplete"})
"""Acceptance values an approval can only pass with an explicit override (D-055)."""

REQUEST_TTL = timedelta(hours=24)
DEFAULT_GRANT_HOURS = 24
MAX_GRANT_HOURS = 720

_DIGEST = re.compile(r"[0-9a-f]{64}")
_CODE = re.compile(r"[0-9a-f]{12}")


def confirmation_code(digest: str) -> str:
    """The first 12 hex characters of a digest, which the owner repeats to approve."""
    if not _DIGEST.fullmatch(digest):
        raise ValueError("a confirmation code needs a digest")
    return digest[:12]


def code_matches(digest: str, code: str) -> bool:
    if not _CODE.fullmatch(code):
        return False
    return hmac.compare_digest(confirmation_code(digest), code)
