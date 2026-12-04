"""What the dispatcher records through. It knows nothing about how records are kept.

``begin`` is the single point where a disclosure decision, the spending of grants and the new
attempt are saved together. A provider is called only after it returns an execution id.
"""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

from talos.forge.contract import ProviderEvent, ProviderStatus, Usage
from talos.models import ContentItem
from talos.sentinel.policy import Decision


@dataclass(frozen=True)
class AttemptOutcome:
    """A finished call reduced to validated values. ``None`` usage is unknown, never zero."""

    status: ProviderStatus
    events: tuple[ProviderEvent, ...] = ()
    dropped_events: int = 0
    usage: Usage | None = None
    retry_after_seconds: int | None = None
    output: ContentItem | None = None


@dataclass(frozen=True)
class Authorization:
    decision: Decision
    execution_id: str | None
    """``None`` when the decision denied the request: no attempt was started."""


class DispatchJournal(Protocol):
    @property
    def binding(self) -> object | None:
        """The storage this journal commits to. Grants must commit to the same one."""
        ...

    def begin(
        self, task_id: str, destination_id: str, decide: Callable[[], Decision]
    ) -> Authorization:
        """Check the task, call ``decide``, then commit the decision, any spent grants and
        a ``calling`` attempt in one transaction. Raises before ``decide`` if the task
        cannot be dispatched."""
        ...

    def finish(self, execution_id: str, outcome: AttemptOutcome) -> None:
        """Save the outcome. The same outcome again changes nothing; a different one raises."""
        ...

    def interrupt(self, execution_id: str) -> None:
        """Mark an unfinished attempt as possibly having run. Repeating it changes nothing."""
        ...
