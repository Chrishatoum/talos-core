"""Disclosure grants kept in the state database, so a restart cannot revive a spent one.

Rows are never deleted: a spent or revoked id stays so for good. ``lock`` is a database
transaction, so checking and spending commit together with whatever else joins it.
"""

from collections.abc import Iterable
from contextlib import AbstractContextManager

from pydantic import ValidationError

from talos.errors import ConflictError, GrantError, StateError
from talos.memory.database import Database
from talos.memory.records import parse_time, timestamp
from talos.models import Purpose
from talos.sentinel.authorizer import Clock
from talos.sentinel.grants import DisclosureGrant, ExactGrant, StandingGrant

_COLUMNS = "grant_id, kind, domain, category, purpose, destination_id, expires_at, content_digest"


class SqliteGrantStore:
    def __init__(self, database: Database, clock: Clock) -> None:
        self._database = database
        self._clock = clock

    @property
    def lock(self) -> AbstractContextManager[None]:
        return self._database.transaction()

    @property
    def binding(self) -> Database:
        return self._database

    def add(self, grant: DisclosureGrant) -> None:
        if type(grant) not in (StandingGrant, ExactGrant):
            raise GrantError("only disclosure grants are accepted")
        digest = grant.content_digest if isinstance(grant, ExactGrant) else None
        try:
            with self._database.transaction():
                self._database.execute(
                    "INSERT INTO grants (grant_id, kind, domain, category, purpose,"
                    " destination_id, expires_at, content_digest, state, changed_at)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'usable', ?)",
                    (
                        grant.grant_id,
                        "exact" if digest else "standing",
                        grant.domain,
                        grant.category,
                        grant.purpose.value,
                        grant.destination_id,
                        grant.expires_at.isoformat(),
                        digest,
                        timestamp(self._clock),
                    ),
                )
        except ConflictError:
            raise GrantError("grant id has already been used") from None

    def revoke(self, grant_id: str) -> None:
        with self._database.transaction():
            if not self._database.query("SELECT 1 FROM grants WHERE grant_id = ?", (grant_id,)):
                raise GrantError("unknown grant id")
            self._database.execute(
                "UPDATE grants SET state = 'revoked', changed_at = ?"
                " WHERE grant_id = ? AND state = 'usable'",
                (timestamp(self._clock), grant_id),
            )

    def revoke_all(self) -> int:
        with self._database.transaction():
            return self._database.execute(
                "UPDATE grants SET state = 'revoked', changed_at = ? WHERE state = 'usable'",
                (timestamp(self._clock),),
            )

    def consume(self, grant_ids: Iterable[str]) -> None:
        """Spend every grant or none. A spent or revoked grant is never spendable again."""
        with self._database.transaction():
            for grant_id in grant_ids:
                changed = self._database.execute(
                    "UPDATE grants SET state = 'spent', changed_at = ?"
                    " WHERE grant_id = ? AND state = 'usable'",
                    (timestamp(self._clock), grant_id),
                )
                if changed != 1:
                    raise GrantError("grant is no longer usable")

    def usable(self) -> tuple[DisclosureGrant, ...]:
        rows = self._database.query(
            f"SELECT {_COLUMNS} FROM grants WHERE state = 'usable' ORDER BY rowid"  # noqa: S608
        )
        return tuple(_grant(row) for row in rows)


def _grant(row: tuple[object, ...]) -> DisclosureGrant:
    grant_id, kind, domain, category, purpose, destination, expires, digest = row
    try:
        scope = {
            "grant_id": grant_id,
            "domain": domain,
            "category": category,
            "purpose": Purpose(str(purpose)),
            "destination_id": destination,
            "expires_at": parse_time(expires),
        }
        if kind == "exact":
            return ExactGrant.model_validate({**scope, "content_digest": digest}, strict=False)
        if kind == "standing" and digest is None:
            return StandingGrant.model_validate(scope, strict=False)
    except (ValidationError, ValueError):
        pass
    raise StateError("a stored grant is invalid")
