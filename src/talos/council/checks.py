"""Deterministic structure checks, run locally on the exact draft bytes (D-042).

They send nothing anywhere. The specification is stored as content, so heading and field
names never reach the database.
"""

import json
from typing import Annotated, Literal

from pydantic import Field, StringConstraints, ValidationError, model_validator

from talos.errors import StateError
from talos.models import StrictModel

MAX_DRAFT_BYTES = 1024 * 1024
MAX_ENTRIES = 20

Heading = Annotated[str, StringConstraints(pattern=r"^#[^\r\n]{0,255}$")]
FieldName = Annotated[str, StringConstraints(min_length=1, max_length=128, pattern=r"^[^\r\n]+$")]


class StructureChecks(StrictModel):
    format: Literal["text", "json"] = "text"
    max_bytes: Annotated[int, Field(ge=1, le=MAX_DRAFT_BYTES)] | None = None
    headings: Annotated[tuple[Heading, ...], Field(max_length=MAX_ENTRIES)] = ()
    json_fields: Annotated[tuple[FieldName, ...], Field(max_length=MAX_ENTRIES)] = ()

    @model_validator(mode="after")
    def _fields_need_json(self) -> "StructureChecks":
        if self.json_fields and self.format != "json":
            raise ValueError("json fields need the json format")
        return self


def encode_checks(spec: StructureChecks) -> bytes:
    return json.dumps(
        spec.model_dump(mode="json"), sort_keys=True, separators=(",", ":"), ensure_ascii=True
    ).encode()


def decode_checks(data: bytes) -> StructureChecks:
    try:
        return StructureChecks.model_validate_json(data)
    except ValidationError:
        raise StateError("a stored check specification is invalid") from None


def run_checks(spec: StructureChecks | None, draft: bytes) -> bool:
    """Non-empty UTF-8 always; then the declared checks. Any doubt fails."""
    if not draft:
        return False
    try:
        text = draft.decode("utf-8")
    except UnicodeDecodeError:
        return False
    if spec is None:
        return True
    if spec.max_bytes is not None and len(draft) > spec.max_bytes:
        return False
    lines = text.splitlines()
    for heading in spec.headings:
        if not any(line == heading or line.startswith(heading + " ") for line in lines):
            return False
    if spec.format == "json":
        try:
            parsed = json.loads(text)
        except ValueError:
            return False
        if not isinstance(parsed, dict):
            return False
        if any(name not in parsed for name in spec.json_fields):
            return False
    return True
