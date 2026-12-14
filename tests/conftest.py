import socket
from collections.abc import Iterator
from pathlib import Path
from typing import NoReturn

import pytest

from talos.memory.database import Database
from talos.memory.grants import SqliteGrantStore
from talos.sentinel.grants import Grants, GrantStore
from tests.dispatch_world import close_memory
from tests.execution_world import execution
from tests.layout import Layout, make_layout
from tests.memory_world import FakeClock, StoreFactory
from tests.process_world import assert_nothing_left


def _blocked(*args: object, **kwargs: object) -> NoReturn:
    raise RuntimeError("network access is disabled in tests")


def _local_only(method: str) -> object:
    real = getattr(socket.socket, method)

    def guarded(self: socket.socket, *args: object, **kwargs: object) -> object:
        if self.family != socket.AF_UNIX:
            _blocked()
        return real(self, *args, **kwargs)

    return guarded


@pytest.fixture(autouse=True)
def _no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """Guards this Python process only. It is not a sandbox. Local Unix sockets stay open:
    the control socket is one (D1); every network family is refused."""
    for method in ("connect", "connect_ex", "sendto"):
        monkeypatch.setattr(socket.socket, method, _local_only(method))
    monkeypatch.setattr(socket, "getaddrinfo", _blocked)


@pytest.fixture(autouse=True)
def _close_memory() -> Iterator[None]:
    yield
    close_memory()


@pytest.fixture
def layout(tmp_path: Path) -> Layout:
    return make_layout(tmp_path.resolve())


@pytest.fixture
def pid_dir(tmp_path: Path) -> Iterator[Path]:
    """Where fake programs record their ids. Fails the test if any is still running."""
    directory = tmp_path.resolve() / "pids"
    directory.mkdir()
    yield directory
    assert_nothing_left(directory)


@pytest.fixture(params=["memory", "sqlite"])
def new_store(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[StoreFactory]:
    """Builds grant stores of each kind. Every store is closed after the test."""
    databases: list[Database] = []

    def build() -> Grants:
        if request.param == "memory":
            return GrantStore()
        database = Database.open(_fresh_state(tmp_path, len(databases)))
        databases.append(database)
        return SqliteGrantStore(database, FakeClock())

    yield build
    for database in databases:
        database.close()


def _fresh_state(base: Path, number: int) -> Path:
    state = base / f"grant-state-{number}"
    state.mkdir(mode=0o700)
    return state


__all__ = ["execution"]
