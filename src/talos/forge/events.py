"""Bounded, content-free record of one provider call."""

from talos.forge.contract import EventKind, ProviderEvent
from talos.forge.validation import check_event

MAX_EVENTS = 100


class EventRecorder:
    """Keeps at most ``MAX_EVENTS`` provider events between ``started`` and ``finished``."""

    def __init__(self, max_output_bytes: int) -> None:
        self._max_output_bytes = max_output_bytes
        self._progress: list[ProviderEvent] = []
        self._open = True
        self.dropped = 0

    def emit(self, event: ProviderEvent) -> None:
        """The provider's event sink. It never raises into the provider."""
        if not self._open:
            return
        checked = check_event(event, self._max_output_bytes)
        if checked is None or len(self._progress) >= MAX_EVENTS:
            self.dropped += 1
            return
        self._progress.append(checked)

    def finish(self) -> tuple[ProviderEvent, ...]:
        self._open = False
        return (
            ProviderEvent(EventKind.STARTED),
            *self._progress,
            ProviderEvent(EventKind.FINISHED),
        )
