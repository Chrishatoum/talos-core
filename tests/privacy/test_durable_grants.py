"""Grants kept in the state database: what a restart does and does not bring back."""

import sqlite3
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from talos.errors import GrantError, StateError
from talos.memory.database import Database
from talos.memory.grants import SqliteGrantStore
from talos.models import Classification
from talos.sentinel.authorizer import DisclosureAuthorizer
from tests.builders import REGISTRY, exact, item, request, standing
from tests.memory_world import START, FakeClock

Opener = Callable[[], SqliteGrantStore]


@pytest.fixture
def state(tmp_path: Path) -> Path:
    root = tmp_path / "state"
    root.mkdir(mode=0o700)
    return root


@pytest.fixture
def open_store(state: Path) -> Iterator[Opener]:
    opened: list[Database] = []

    def opener() -> SqliteGrantStore:
        database = Database.open(state)
        opened.append(database)
        return SqliteGrantStore(database, FakeClock())

    yield opener
    for database in opened:
        database.close()


def restart(open_store: Opener, store: SqliteGrantStore) -> SqliteGrantStore:
    store._database.close()
    return open_store()


def test_spent_and_revoked_survive_restart(open_store: Opener, state: Path) -> None:
    content = item(Classification.CONFIDENTIAL)
    store = open_store()
    store.add(exact(content.digest, grant_id="spent"))
    store.add(exact(content.digest, grant_id="revoked"))
    store.revoke("revoked")
    store.consume(["spent"])
    store = restart(open_store, store)
    assert store.usable() == ()
    with pytest.raises(GrantError):
        store.consume(["spent"])
    with pytest.raises(GrantError):
        store.consume(["revoked"])


def test_unused_grant_survives_restart(open_store: Opener) -> None:
    store = open_store()
    store.add(standing())
    store = restart(open_store, store)
    assert [g.grant_id for g in store.usable()] == ["s1"]


def test_id_cannot_be_reused_after_restart(open_store: Opener) -> None:
    content = item(Classification.CONFIDENTIAL)
    store = open_store()
    store.add(exact(content.digest, grant_id="once"))
    store.consume(["once"])
    store = restart(open_store, store)
    with pytest.raises(GrantError):
        store.add(exact(content.digest, grant_id="once"))


def test_revoking_a_spent_grant_leaves_it_spent(open_store: Opener) -> None:
    content = item(Classification.CONFIDENTIAL)
    store = open_store()
    store.add(exact(content.digest))
    store.consume(["e1"])
    store.revoke("e1")
    rows = store._database.query("SELECT state FROM grants")
    assert rows == [("spent",)]


def test_invalid_row_fails_closed(open_store: Opener, state: Path) -> None:
    store = open_store()
    store.add(standing())
    store._database.close()
    connection = sqlite3.connect(state / "memory" / "talos.db")
    connection.execute("UPDATE grants SET expires_at = 'not-a-real-time-at-all!'")
    connection.commit()
    connection.close()
    store = open_store()
    with pytest.raises(StateError):
        store.usable()
    gate = DisclosureAuthorizer(REGISTRY, store, clock=lambda: START)
    with pytest.raises(StateError):
        gate.authorize(request(item()))


def test_rolled_back_transaction_keeps_grant_usable(open_store: Opener) -> None:
    content = item(Classification.CONFIDENTIAL)
    store = open_store()
    store.add(exact(content.digest))
    with pytest.raises(ValueError), store.lock:
        store.consume(["e1"])
        raise ValueError
    assert [g.grant_id for g in store.usable()] == ["e1"]


def test_uncommitted_spend_is_invisible_to_another_connection(
    open_store: Opener, state: Path
) -> None:
    content = item(Classification.CONFIDENTIAL)
    store = open_store()
    store.add(exact(content.digest))
    with store.lock:
        store.consume(["e1"])
        other = sqlite3.connect(state / "memory" / "talos.db")
        assert other.execute("SELECT state FROM grants").fetchall() == [("usable",)]
        other.close()
    other = sqlite3.connect(state / "memory" / "talos.db")
    assert other.execute("SELECT state FROM grants").fetchall() == [("spent",)]
    other.close()


def test_binding_is_the_database(open_store: Opener) -> None:
    store = open_store()
    assert store.binding is store._database


def test_row_breaking_a_constraint_stops_startup(open_store: Opener, state: Path) -> None:
    store = open_store()
    store.add(standing())
    store._database.close()
    connection = sqlite3.connect(state / "memory" / "talos.db")
    connection.execute("PRAGMA ignore_check_constraints=ON")
    connection.execute("UPDATE grants SET purpose = 'anything'")
    connection.commit()
    connection.close()
    with pytest.raises(StateError):
        open_store()
