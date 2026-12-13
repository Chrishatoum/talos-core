"""How many runs may be in progress, and which destinations are held.

A held run keeps its slot, in this process and, through the run records, after a restart.
There is no way to free a hold here: only the owner's release removes the record. All
methods are synchronous, so a reservation is atomic on one event loop.
"""

from collections import Counter
from collections.abc import Callable

from talos.forge.ledger import RunLedger

DEFAULT_TOTAL = 4
DEFAULT_PER_DESTINATION = 1


class Slot:
    """One reservation. Closing it more than once has no further effect."""

    def __init__(
        self,
        live: Counter[str],
        destination_id: str,
        on_release: Callable[[str], None] | None = None,
    ) -> None:
        self._live = live
        self._destination_id: str | None = destination_id
        self._on_release = on_release

    def close(self) -> None:
        if self._destination_id is not None:
            destination_id, self._destination_id = self._destination_id, None
            self._live[destination_id] -= 1
            if self._on_release is not None:
                self._on_release(destination_id)


class CapacityLimiter:
    def __init__(
        self,
        ledger: RunLedger | None = None,
        *,
        total: int = DEFAULT_TOTAL,
        per_destination: int = DEFAULT_PER_DESTINATION,
    ) -> None:
        if total < 1 or per_destination < 1:
            raise ValueError("capacity limits must be positive")
        self._total = total
        self._per_destination = per_destination
        self._ledger = ledger
        self._live: Counter[str] = Counter()
        records = ledger.records() if ledger else ()
        self._held = {record.run_id: record.destination_id for record in records}
        self._hold_everything = ledger.unreadable if ledger else False
        self.on_release: Callable[[str], None] | None = None
        """Called with the destination whenever a live slot closes (a scheduler wake-up)."""

    @property
    def ledger(self) -> RunLedger | None:
        """The records whose runs this limiter holds."""
        return self._ledger

    def try_reserve(self, destination_id: str) -> Slot | None:
        """Reserve now or not at all."""
        if (
            self.is_held(destination_id)
            or self._live[destination_id] >= self._per_destination
            or self._live.total() + len(self._held) >= self._total
        ):
            return None
        self._live[destination_id] += 1
        return Slot(self._live, destination_id, self.on_release)

    def has_room(
        self, destination_id: str, *, pending_here: int = 0, pending_total: int = 0
    ) -> bool:
        """Whether ``try_reserve`` would succeed after ``pending`` reservations still to be
        made (here, and in total). Reserves nothing."""
        return not (
            self.is_held(destination_id)
            or self._live[destination_id] + pending_here >= self._per_destination
            or self._live.total() + pending_total + len(self._held) >= self._total
        )

    def in_use(self, destination_id: str) -> int:
        """Live slots at the destination (held runs are reported by ``is_held``)."""
        return self._live[destination_id]

    def hold(self, destination_id: str, run_id: str) -> None:
        """Cleanup of a run is unconfirmed: disable the destination and keep a slot."""
        self._held[run_id] = destination_id

    def is_held(self, destination_id: str) -> bool:
        return self._hold_everything or destination_id in self._held.values()
