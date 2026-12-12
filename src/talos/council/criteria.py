"""Acceptance criteria with stable ids ``c1..cN``, assigned by position when a plan is stored
(D-046). Plans are immutable once stored, so the ids never change."""

import json

MAX_CRITERIA = 50


def criterion_ids(count: int) -> tuple[str, ...]:
    return tuple(f"c{position}" for position in range(1, count + 1))


def encode_criteria(items: tuple[bytes, ...]) -> bytes:
    """The stored criteria document: canonical JSON holding each id and its text."""
    document = {
        "criteria": [
            {"id": identifier, "text": text.decode("utf-8")}
            for identifier, text in zip(criterion_ids(len(items)), items, strict=True)
        ]
    }
    return json.dumps(document, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()
