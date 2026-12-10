"""Destination pauses: an owner-clearance pause is never replaced by a cooldown, overlapping
cooldowns keep the later end, and clearing leaves a record."""

from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import pytest

from talos.memory.scheduling import SchedulingStore
from tests.memory_world import START, MemoryWorld, memory_world

DEST = "fake-cloud"


@pytest.fixture
def world(tmp_path: Path) -> Iterator[MemoryWorld]:
    with memory_world(tmp_path / "state") as built:
        yield built


@pytest.fixture
def store(world: MemoryWorld) -> SchedulingStore:
    return SchedulingStore(world.database, world.content, world.clock)


def current(store: SchedulingStore) -> tuple[str, object, str]:
    state = store.destination_states()[DEST]
    return state.state, state.until, state.reason


@pytest.mark.parametrize("pause_first", [True, False])
def test_owner_clearance_pause_survives_a_cooldown_in_either_order(
    store: SchedulingStore, pause_first: bool
) -> None:
    def pause() -> None:
        store.pause(DEST, "auth_error")

    def cool() -> None:
        store.cool(DEST, START + timedelta(minutes=5), "unavailable")

    for step in (pause, cool) if pause_first else (cool, pause):
        step()
    assert current(store) == ("paused", None, "auth_error")


@pytest.mark.parametrize("longer_first", [True, False])
def test_overlapping_cooldowns_keep_the_later_end(
    store: SchedulingStore, longer_first: bool
) -> None:
    def longer() -> None:
        store.cool(DEST, START + timedelta(minutes=5), "unavailable")

    def shorter() -> None:
        store.cool(DEST, START + timedelta(seconds=90), "rate_limited")

    for step in (longer, shorter) if longer_first else (shorter, longer):
        step()
    assert current(store) == ("cooling", START + timedelta(minutes=5), "unavailable")


def test_a_rate_limit_with_no_delay_also_needs_the_owner(store: SchedulingStore) -> None:
    store.pause(DEST, "rate_limited")
    store.cool(DEST, START + timedelta(minutes=5), "unavailable")
    store.pause(DEST, "auth_error")  # a second owner pause keeps the first reason
    assert current(store) == ("paused", None, "rate_limited")


def test_clearing_keeps_a_record_of_who_cleared_what(
    world: MemoryWorld, store: SchedulingStore
) -> None:
    store.pause(DEST, "auth_error")
    world.clock.advance(minutes=7)
    store.clear_destination(DEST, cleared_by="owner")
    assert store.destination_states() == {}
    rows = world.database.query(
        "SELECT destination_id, cleared_at, cleared_by, paused_state, paused_reason, paused_at"
        " FROM destination_clearances"
    )
    assert rows == [
        (
            DEST,
            (START + timedelta(minutes=7)).isoformat(),
            "owner",
            "paused",
            "auth_error",
            START.isoformat(),
        )
    ]
    store.clear_destination(DEST, cleared_by="owner")  # nothing paused: nothing recorded
    assert world.database.query("SELECT count(*) FROM destination_clearances") == [(1,)]
