"""Trusted template that turns an owner's Telegram submission into a one-task plan (D-061).

The label comes from the owner's configuration. A message may raise it to CONFIDENTIAL but
never lower it, and RESTRICTED or SECRET submissions are refused before anything is stored.
"""

from typing import Annotated

from pydantic import Field

from talos.atlas.plan import Plan, PlannedGoal, PlannedTask, Role
from talos.config import SubmissionConfig
from talos.council.levels import ReviewLevel
from talos.errors import SubmissionError
from talos.models import Classification, ContentLabel, StrictModel

MAX_SUBMISSION_BYTES = 4096
_ORDER = tuple(Classification)
_PREFIXES = {level.value: level for level in Classification}


class Submission(StrictModel):
    classification: Classification
    body: Annotated[bytes, Field(min_length=1, max_length=MAX_SUBMISSION_BYTES)] = Field(
        repr=False, exclude=True
    )


def parse_submission(text: str, config: SubmissionConfig) -> Submission:
    default = Classification(config.classification)
    classification = default
    body = text.strip()
    head, colon, rest = body.partition(":")
    named = _PREFIXES.get(head.strip().lower()) if colon else None
    if named is not None:
        if named in (Classification.RESTRICTED, Classification.SECRET):
            raise SubmissionError("restricted and secret work cannot be submitted through Telegram")
        if _ORDER.index(named) < _ORDER.index(default):
            raise SubmissionError("a message cannot lower the configured classification")
        classification, body = named, rest.strip()
    data = body.encode("utf-8")
    if not data:
        raise SubmissionError("the task text is empty")
    if len(data) > MAX_SUBMISSION_BYTES:
        raise SubmissionError("the task text is longer than 4096 bytes")
    return Submission(classification=classification, body=data)


def submission_plan(
    submission: Submission, config: SubmissionConfig, owner_id: str, goal_id: str
) -> Plan:
    label = ContentLabel(
        classification=submission.classification,
        domains=frozenset({config.domain}),
        categories=frozenset({config.category}),
    )
    task = PlannedTask(
        key="draft",
        role=Role.WRITER,
        label=label,
        requirements=submission.body,
        criteria=tuple(criterion.encode("utf-8") for criterion in config.criteria),
        review_level=ReviewLevel(config.review_level),
    )
    goal = PlannedGoal(
        goal_id=goal_id, owner_id=owner_id, domain=config.domain, priority=1, label=label
    )
    return Plan(
        goal=goal, goal_text=submission.body, scope=frozenset({config.domain}), tasks=(task,)
    )
