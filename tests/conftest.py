import socket
from pathlib import Path
from typing import NoReturn

import pytest

from tests.layout import Layout, make_layout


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
