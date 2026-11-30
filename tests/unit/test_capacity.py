from collections.abc import Iterator
from pathlib import Path

import pytest

from talos.forge.capacity import CapacityLimiter, Slot
from talos.forge.ledger import RunLedger

A = "destination-a"
B = "destination-b"


@pytest.fixture
def state(tmp_path: Path) -> Path:
    directory = tmp_path.resolve() / "state"
    directory.mkdir(mode=0o700)
    return directory


@pytest.fixture
def ledger(state: Path) -> Iterator[RunLedger]:
    value = RunLedger.open(state)
    yield value
    value.close()


def reserved(limiter: CapacityLimiter, destination: str) -> Slot:
    slot = limiter.try_reserve(destination)
    assert slot is not None
    return slot


def test_defaults_are_four_in_total_and_one_each() -> None:
    limiter = CapacityLimiter()
    for index in range(4):
        reserved(limiter, f"destination-{index}")
        assert limiter.try_reserve(f"destination-{index}") is None
    assert limiter.try_reserve("destination-4") is None


def test_per_destination_and_total_limits() -> None:
    limiter = CapacityLimiter(total=3, per_destination=2)
    first = reserved(limiter, A)
    reserved(limiter, A)
    assert limiter.try_reserve(A) is None
    reserved(limiter, B)
    assert limiter.try_reserve(B) is None  # total reached
    first.close()
    reserved(limiter, B)
    assert limiter.try_reserve(B) is None


def test_closing_twice_frees_once() -> None:
    limiter = CapacityLimiter(total=2, per_destination=2)
    first = reserved(limiter, A)
    reserved(limiter, A)
    first.close()
    first.close()
    reserved(limiter, A)
    assert limiter.try_reserve(A) is None


def test_hold_keeps_the_slot_after_close() -> None:
    limiter = CapacityLimiter()
    slot = reserved(limiter, A)
    limiter.hold(A, "run-1")
    slot.close()
    assert limiter.try_reserve(A) is None
    assert limiter.is_held(A)
    assert not limiter.is_held(B)


def test_held_destination_refuses_even_below_its_limit() -> None:
    limiter = CapacityLimiter(per_destination=2)
    limiter.hold(A, "run-1")
    assert limiter.try_reserve(A) is None
    reserved(limiter, B)


def test_holds_count_against_the_total() -> None:
    limiter = CapacityLimiter(total=1)
    limiter.hold(A, "run-1")
    assert limiter.try_reserve(B) is None


def test_holding_one_run_twice_counts_once() -> None:
    limiter = CapacityLimiter(total=2)
    limiter.hold(A, "run-1")
    limiter.hold(A, "run-1")
    reserved(limiter, B)


def test_records_at_startup_are_held(state: Path) -> None:
    first = RunLedger.open(state)
    first.create(A)
    first.close()
    second = RunLedger.open(state)
    limiter = CapacityLimiter(second, total=2)
    assert limiter.is_held(A)
    assert limiter.try_reserve(A) is None
    reserved(limiter, B)
    assert limiter.try_reserve("destination-c") is None
    second.close()


def test_a_run_in_progress_is_not_counted_twice(ledger: RunLedger) -> None:
    limiter = CapacityLimiter(ledger, total=2)
    slot = reserved(limiter, A)
    ledger.create(A)  # a record made during this process belongs to the live slot
    reserved(limiter, B)
    assert not limiter.is_held(A)
    slot.close()


def test_unreadable_ledger_holds_everything(state: Path) -> None:
    RunLedger.open(state).close()
    (state / "runs" / "notes.txt").write_text("synthetic")
    ledger = RunLedger.open(state)
    limiter = CapacityLimiter(ledger)
    assert limiter.is_held(A)
    assert limiter.try_reserve(A) is None
    assert limiter.try_reserve(B) is None
    ledger.close()


@pytest.mark.parametrize(("total", "per_destination"), [(0, 1), (1, 0), (-1, 1)])
def test_limits_must_be_positive(total: int, per_destination: int) -> None:
    with pytest.raises(ValueError):
        CapacityLimiter(total=total, per_destination=per_destination)
