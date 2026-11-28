"""Validated, extensible registries. Anything not registered is denied."""

from typing import Self

from pydantic import model_validator

from talos.models import Destination, Name, StrictModel


class PolicyRegistry(StrictModel):
    domains: frozenset[Name]
    categories: frozenset[Name]
    destinations: tuple[Destination, ...]

    @model_validator(mode="after")
    def _unique_destinations(self) -> Self:
        ids = [destination.destination_id for destination in self.destinations]
        if len(ids) != len(set(ids)):
            raise ValueError("destination ids must be unique")
        return self

    def destination(self, destination_id: str) -> Destination | None:
        return next((d for d in self.destinations if d.destination_id == destination_id), None)
