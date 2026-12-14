"""Telegram submissions become a trusted one-task plan with the configured label (D-061)."""

import pytest

from talos.atlas.intake import parse_submission, submission_plan
from talos.atlas.plan import validate_plan
from talos.config import SubmissionConfig
from talos.council.levels import ReviewLevel
from talos.errors import SubmissionError
from talos.models import Classification
from tests.builders import REGISTRY


def _config(
    classification: str = "internal", level: str = "independent_and_owner"
) -> SubmissionConfig:
    return SubmissionConfig.model_validate(
        {
            "classification": classification,
            "domain": "university",
            "category": "deadlines",
            "criteria": ("Covers every listed exam", "Fits the stated week"),
            "review_level": level,
        }
    )


def test_label_is_the_configured_default() -> None:
    submission = parse_submission("Plan a synthetic revision week", _config())
    assert submission.classification is Classification.INTERNAL
    assert submission.body == b"Plan a synthetic revision week"


def test_confidential_prefix_raises() -> None:
    submission = parse_submission("Confidential:  synthetic notes", _config())
    assert submission.classification is Classification.CONFIDENTIAL
    assert submission.body == b"synthetic notes"


@pytest.mark.parametrize("prefix", ["restricted:", "SECRET:", "secret :"])
def test_restricted_and_secret_prefixes_are_refused(prefix: str) -> None:
    with pytest.raises(SubmissionError, match="restricted and secret") as caught:
        parse_submission(f"{prefix} synthetic body", _config())
    assert "synthetic body" not in str(caught.value)


@pytest.mark.parametrize("prefix", ["public:", "internal:"])
def test_lowering_is_impossible(prefix: str) -> None:
    with pytest.raises(SubmissionError, match="lower"):
        parse_submission(f"{prefix} synthetic body", _config("confidential"))


def test_restating_the_default_is_allowed() -> None:
    submission = parse_submission("internal: synthetic body", _config())
    assert submission.classification is Classification.INTERNAL
    assert submission.body == b"synthetic body"


@pytest.mark.parametrize("text", ["", "   ", "confidential:", "x" * 4097])
def test_empty_and_oversized_text_refused(text: str) -> None:
    with pytest.raises(SubmissionError):
        parse_submission(text, _config())


def test_repr_hides_the_body() -> None:
    assert "synthetic" not in repr(parse_submission("synthetic body", _config()))


def test_plan_has_one_writer_task_at_the_configured_level() -> None:
    config = _config("confidential", "independent")
    plan = submission_plan(
        parse_submission("synthetic body", config), config, owner_id="owner-1", goal_id="a" * 32
    )
    assert validate_plan(plan, REGISTRY) == ("draft",)
    (task,) = plan.tasks
    assert task.review_level is ReviewLevel.INDEPENDENT
    assert task.criteria == (b"Covers every listed exam", b"Fits the stated week")
    assert task.label.classification is Classification.CONFIDENTIAL
    assert plan.goal.label == task.label
    assert plan.goal.owner_id == "owner-1"
    assert task.requirements == b"synthetic body"
