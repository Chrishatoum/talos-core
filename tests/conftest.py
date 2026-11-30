import socket
from collections.abc import Iterator
from pathlib import Path
from typing import NoReturn

import pytest

from tests.execution_world import execution
from tests.layout import Layout, make_layout
from tests.process_world import assert_nothing_left


def _blocked(*args: object, **kwargs: object) -> NoReturn:
    raise RuntimeError("network access is disabled in tests")


@pytest.fixture(autouse=True)
def _no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """Guards this Python process only. It is not a sandbox."""
    for method in ("connect", "connect_ex", "sendto"):
        monkeypatch.setattr(socket.socket, method, _blocked)
    monkeypatch.setattr(socket, "getaddrinfo", _blocked)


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


__all__ = ["execution"]
