"""Verification state in the database: lineage, verifications, review tasks, replies and
revisions (D-045 to D-050).

Rows hold ids, closed values, digests, counts and times only. Corrections and criteria live in
content files.
"""

from talos.errors import StateError
from talos.memory.content import ContentStore
from talos.memory.database import Database
from talos.sentinel.authorizer import Clock


class VerificationStore:
    def __init__(self, database: Database, content: ContentStore, clock: Clock) -> None:
        self._db = database
        self._content = content
        self._clock = clock

    # -- lineage --------------------------------------------------------------------------

    def contributors(self, execution_id: str) -> frozenset[str] | None:
        """Every vendor that contributed to this draft: its own attempt's vendor and, through
        recorded sources, every upstream draft, earlier version and correction. ``None`` when
        any part of the lineage is unknown, which fails closed (D-045)."""
        found: set[str] = set()
        seen: set[str] = set()
        pending = [execution_id]
        while pending:
            current = pending.pop()
            if current in seen:
                continue
            seen.add(current)
            rows = self._db.query(
                "SELECT vendor FROM executions WHERE execution_id = ?", (current,)
            )
            if not rows or rows[0][0] is None:
                return None
            found.add(str(rows[0][0]))
            for kind, source_execution, source_verification in self._db.query(
                "SELECT kind, source_execution, source_verification FROM attempt_sources"
                " WHERE execution_id = ? ORDER BY position",
                (current,),
            ):
                if kind == "corrections":
                    vendor = self._db.query(
                        "SELECT reviewer_vendor FROM verifications WHERE verification_id = ?",
                        (source_verification,),
                    )
                    if not vendor or vendor[0][0] is None:
                        return None
                    found.add(str(vendor[0][0]))
                elif kind in ("input", "previous_draft"):
                    pending.append(str(source_execution))
                elif kind != "reviewed_draft":
                    raise StateError("a stored attempt source is invalid")
        return frozenset(found)
