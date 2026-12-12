"""What the dispatcher records through. It knows nothing about how records are kept.

``begin`` is the single point where a disclosure decision, the spending of grants and the new
attempt are saved together. A provider is called only after it returns an execution id.
"""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Annotated, Literal, Protocol

from pydantic import StringConstraints

from talos.forge.contract import ProviderEvent, ProviderStatus, Usage
from talos.models import ContentItem, StrictModel
from talos.sentinel.policy import Decision


class AttemptSource(StrictModel):
    """Something an attempt is sent that came from an earlier attempt: an input draft, the
    previous draft of a revision, the draft under review, or a verification's corrections.

    Recorded by id, never by bytes, so lineage follows what was actually sent (D-045, D-050).
    """

    kind: Literal["input", "previous_draft", "corrections", "reviewed_draft"]
    reference: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{32}$")]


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
        self,
        task_id: str,
        destination_id: str,
        decide: Callable[[], Decision],
        *,
        vendor: str | None = None,
        sources: tuple[AttemptSource, ...] = (),
    ) -> Authorization:
        """Check the task and its sources, call ``decide``, then commit the decision, any
        spent grants and a ``calling`` attempt with its vendor and sources in one transaction.
        Raises before ``decide`` if the task cannot be dispatched or a source is unknown.
        ``vendor=None`` leaves the attempt's lineage unknown."""
        ...

    def finish(self, execution_id: str, outcome: AttemptOutcome) -> None:
        """Save the outcome. The same outcome again changes nothing; a different one raises."""
        ...

    def interrupt(self, execution_id: str) -> None:
        """Mark an unfinished attempt as possibly having run. Repeating it changes nothing."""
        ...
