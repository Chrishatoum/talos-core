from typing import Any

import pytest
from pydantic import ValidationError

from talos.forge.command import CommandSpec, ResourceLimits, Timing
from talos.forge.contract import ProviderStatus

VALID: dict[str, Any] = {"destination_id": "synthetic-cloud", "executable": "/usr/bin/true"}


def test_valid_spec_has_bounded_defaults() -> None:
    spec = CommandSpec(**VALID)
    assert spec.arguments == ()
    assert spec.environment == ()
    assert spec.limits == ResourceLimits(
        cpu_seconds=60, file_size_bytes=16 * 1024 * 1024, open_files=64
    )
    assert Timing() == Timing(
        term_grace_seconds=2.0,
        confirm_timeout_seconds=5.0,
        drain_timeout_seconds=2.0,
        report_timeout_seconds=15.0,
    )


@pytest.mark.parametrize(
    "change",
    [
        {"executable": "true"},
        {"executable": ""},
        {"executable": "/bin/a\x00b"},
        {"arguments": ("a\x00",)},
        {"environment": (("NAME", "a\x00"),)},
        {"environment": (("lower", "x"),)},
        {"environment": (("A=B", "x"),)},
        {"environment": (("NAME\n", "x"),)},
        {"environment": (("NAME", "x"), ("NAME", "y"))},
        {"exit_statuses": ((0, ProviderStatus.AUTH_ERROR),)},
        {"exit_statuses": ((256, ProviderStatus.AUTH_ERROR),)},
        {
            "exit_statuses": (
                (3, ProviderStatus.AUTH_ERROR),
                (3, ProviderStatus.RATE_LIMITED),
            )
        },
        {"exit_statuses": ((3, ProviderStatus.SUCCESS),)},
        {"exit_statuses": ((3, ProviderStatus.BUSY),)},
    ],
)
def test_spec_refuses(change: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        CommandSpec(**{**VALID, **change})


@pytest.mark.parametrize("field", ["cpu_seconds", "file_size_bytes", "open_files"])
def test_limits_must_be_positive(field: str) -> None:
    with pytest.raises(ValidationError):
        ResourceLimits(**{field: 0})


def test_spec_repr_hides_environment() -> None:
    spec = CommandSpec(**VALID, environment=(("TOKEN", "synthetic-marker"),))
    assert "synthetic-marker" not in repr(spec)
    assert "synthetic-marker" not in str(spec)


@pytest.mark.parametrize("value", [0.0, -1.0, float("inf"), float("nan")])
@pytest.mark.parametrize(
    "field",
    [
        "term_grace_seconds",
        "confirm_timeout_seconds",
        "drain_timeout_seconds",
        "report_timeout_seconds",
    ],
)
def test_timing_refuses_non_positive_or_infinite(field: str, value: float) -> None:
    with pytest.raises(ValidationError):
        Timing(**{field: value})
