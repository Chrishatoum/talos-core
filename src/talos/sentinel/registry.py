"""Validated, extensible registries. Anything not registered is denied."""

from typing import Self

from pydantic import model_validator

from talos.models import Destination, Name, StrictModel

RESERVED = "owner"
"""Names owner versions of drafts (D-052); never a destination or a vendor."""


class PolicyRegistry(StrictModel):
    domains: frozenset[Name]
    categories: frozenset[Name]
    destinations: tuple[Destination, ...]

    @model_validator(mode="after")
    def _unique_destinations(self) -> Self:
        ids = [destination.destination_id for destination in self.destinations]
        if len(ids) != len(set(ids)):
            raise ValueError("destination ids must be unique")
        if any(RESERVED in (d.destination_id, d.vendor) for d in self.destinations):
            raise ValueError("the name owner is reserved")
        return self

    def destination(self, destination_id: str) -> Destination | None:
        return next((d for d in self.destinations if d.destination_id == destination_id), None)
