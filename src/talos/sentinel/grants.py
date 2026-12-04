"""Data disclosure grants.

These authorize sending data to a destination and nothing else. Human review of a
recommendation and authorization of an external action are separate concepts that
this store deliberately refuses.

``GrantStore`` keeps state in memory, so a restart discards every grant. A durable store
that keeps spent and revoked ids lives in ``memory.grants``; both satisfy ``Grants``.
"""

import threading
from collections.abc import Iterable
from contextlib import AbstractContextManager
from typing import Annotated, Protocol

from pydantic import AwareDatetime, StringConstraints

from talos.errors import GrantError
from talos.models import Name, Purpose, StrictModel

Digest = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]


class _GrantScope(StrictModel):
    grant_id: Name
    domain: Name
    category: Name
    purpose: Purpose
    destination_id: Name
    expires_at: AwareDatetime


class StandingGrant(_GrantScope):
    """Reusable until expiry or revocation. Covers INTERNAL content only."""


class ExactGrant(_GrantScope):
    """Single use, bound to exact bytes. Covers CONFIDENTIAL content only."""

    content_digest: Digest


DisclosureGrant = StandingGrant | ExactGrant


class Grants(Protocol):
    """What the authorizer needs from a grant store.

    ``lock`` makes check-and-spend atomic. ``binding`` names the storage the store commits
    to (``None`` for stores that share no transaction with anything else).
    """

    @property
    def lock(self) -> AbstractContextManager[object]: ...

    @property
    def binding(self) -> object | None: ...

    def add(self, grant: DisclosureGrant) -> None: ...

    def revoke(self, grant_id: str) -> None: ...

    def revoke_all(self) -> int: ...

    def consume(self, grant_ids: Iterable[str]) -> None: ...

    def usable(self) -> tuple[DisclosureGrant, ...]: ...


class GrantStore:
    binding: None = None

    def __init__(self) -> None:
        self.lock = threading.RLock()
        self._usable: dict[str, DisclosureGrant] = {}
        self._seen: set[str] = set()

    def add(self, grant: DisclosureGrant) -> None:
        # Exact type check: subclasses and look-alike approval objects are refused.
        if type(grant) not in (StandingGrant, ExactGrant):
            raise GrantError("only disclosure grants are accepted")
        with self.lock:
            if grant.grant_id in self._seen:
                raise GrantError("grant id has already been used")
            self._seen.add(grant.grant_id)
            self._usable[grant.grant_id] = grant

    def revoke(self, grant_id: str) -> None:
        with self.lock:
            if grant_id not in self._seen:
                raise GrantError("unknown grant id")
            self._usable.pop(grant_id, None)

    def revoke_all(self) -> int:
        with self.lock:
            count = len(self._usable)
            self._usable.clear()
            return count

    def consume(self, grant_ids: Iterable[str]) -> None:
        with self.lock:
            ids = tuple(grant_ids)
            if len(set(ids)) != len(ids) or any(g not in self._usable for g in ids):
                raise GrantError("grant is no longer usable")
            for grant_id in ids:
                del self._usable[grant_id]

    def usable(self) -> tuple[DisclosureGrant, ...]:
        with self.lock:
            return tuple(self._usable.values())
