"""Programs that trusted code approves, and the limits they run under.

No application code declares a ``CommandSpec``: only tests do, for a fake program.
"""

from typing import Annotated

from pydantic import AfterValidator, Field, StringConstraints

from talos.forge.contract import ProviderStatus
from talos.models import Name, StrictModel

PositiveCount = Annotated[int, Field(gt=0)]
Seconds = Annotated[float, Field(gt=0, allow_inf_nan=False)]
EnvironmentName = Annotated[str, StringConstraints(pattern=r"^[A-Z_][A-Z0-9_]*$")]


def _without_nul(value: str) -> str:
    if "\x00" in value:
        raise ValueError("must not contain a NUL character")
    return value


Text = Annotated[str, AfterValidator(_without_nul)]

# What an exit code may mean. Success is exit 0 only; busy is the dispatcher's own status.
_NOT_AN_EXIT_MEANING = (ProviderStatus.SUCCESS, ProviderStatus.BUSY)


def _absolute(value: str) -> str:
    if not value.startswith("/"):
        raise ValueError("the executable must be an absolute path")
    return value


def _unique_names(value: tuple[tuple[str, str], ...]) -> tuple[tuple[str, str], ...]:
    if len({name for name, _ in value}) != len(value):
        raise ValueError("an environment name is repeated")
    return value


def _exit_meanings(
    value: tuple[tuple[int, ProviderStatus], ...],
) -> tuple[tuple[int, ProviderStatus], ...]:
    if len({code for code, _ in value}) != len(value):
        raise ValueError("an exit code is repeated")
    if any(not 1 <= code <= 255 or status in _NOT_AN_EXIT_MEANING for code, status in value):
        raise ValueError("invalid exit code meaning")
    return value


class ResourceLimits(StrictModel):
    cpu_seconds: PositiveCount = 60
    file_size_bytes: PositiveCount = 16 * 1024 * 1024
    open_files: PositiveCount = 64


class Timing(StrictModel):
    term_grace_seconds: Seconds = 2.0
    confirm_timeout_seconds: Seconds = 5.0
    drain_timeout_seconds: Seconds = 2.0
    report_timeout_seconds: Seconds = 15.0


class CommandSpec(StrictModel):
    """One approved program. Nothing in a request can change any of it."""

    destination_id: Name
    executable: Annotated[Text, AfterValidator(_absolute)]
    arguments: tuple[Text, ...] = ()
    environment: Annotated[
        tuple[tuple[EnvironmentName, Text], ...], AfterValidator(_unique_names)
    ] = Field(default=(), repr=False)
    exit_statuses: Annotated[
        tuple[tuple[int, ProviderStatus], ...], AfterValidator(_exit_meanings)
    ] = ()
    limits: ResourceLimits = ResourceLimits()
