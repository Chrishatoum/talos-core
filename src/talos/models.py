"""Shared privacy models.

Models are strict and immutable. Validation errors hide input values so that content
cannot leak through an exception message.
"""

import hashlib
from collections.abc import Sequence
from enum import StrEnum
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

Name = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_-]{0,63}$")]
"""Identifier for a domain, category, destination, vendor or grant. No wildcards."""


class StrictModel(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, extra="forbid", hide_input_in_errors=True)


class Classification(StrEnum):
    """Closed set of sensitivity levels, listed from least to most sensitive."""

    PUBLIC = "public"
    INTERNAL = "internal"
    CONFIDENTIAL = "confidential"
    RESTRICTED = "restricted"
    SECRET = "secret"  # noqa: S105


_SENSITIVITY = {level: rank for rank, level in enumerate(Classification)}


def effective_classification(value: object) -> Classification:
    """Return the level to enforce. Missing means restricted; anything unknown is an error."""
    if value is None:
        return Classification.RESTRICTED
    if isinstance(value, Classification):
        return value
    raise ValueError("unknown classification")


class Purpose(StrEnum):
    PLANNING = "planning"
    EXECUTION = "execution"
    REVIEW = "review"
    NOTIFICATION = "notification"


class DestinationKind(StrEnum):
    LOCAL_PROCESSOR = "local_processor"
    CLOUD_PROVIDER = "cloud_provider"
    TELEGRAM = "telegram"


class Destination(StrictModel):
    """Where content may be sent.

    ``kind`` is declared by trusted application wiring, never by the provider itself.
    A local program that forwards data to a remote service is a cloud provider.
    """

    destination_id: Name
    kind: DestinationKind
    vendor: Name
    enabled: bool = True


class ContentLabel(StrictModel):
    """Sensitivity (what rules apply), domains (where it lives) and categories (what it is)."""

    classification: Classification | None = None
    domains: frozenset[Name] = Field(min_length=1)
    categories: frozenset[Name] = Field(min_length=1)


class ContentItem(StrictModel):
    """Immutable labelled bytes. The payload is excluded from repr and serialization."""

    label: ContentLabel
    content: bytes = Field(repr=False, exclude=True)

    @property
    def digest(self) -> str:
        return hashlib.sha256(self.content).hexdigest()


def derive_label(inputs: Sequence[ContentLabel]) -> ContentLabel:
    """Label for content derived from ``inputs``: highest level, all domains and categories."""
    if not inputs:
        raise ValueError("derivation requires at least one input label")
    highest = max(
        (effective_classification(label.classification) for label in inputs),
        key=_SENSITIVITY.__getitem__,
    )
    return ContentLabel(
        classification=highest,
        domains=frozenset().union(*(label.domains for label in inputs)),
        categories=frozenset().union(*(label.categories for label in inputs)),
    )


class TaskScope(StrictModel):
    """Domains a task may touch. An empty scope permits nothing."""

    domains: frozenset[Name]


class DisclosureRequest(StrictModel):
    items: tuple[ContentItem, ...] = Field(min_length=1)
    destination_id: str
    purpose: Purpose
    scope: TaskScope
