import socket

import pytest


def test_tests_cannot_resolve_names() -> None:
    with pytest.raises(RuntimeError, match="network"):
        socket.getaddrinfo("example.invalid", 443)


@pytest.mark.parametrize("method", ["connect", "connect_ex"])
def test_tests_cannot_connect(method: str) -> None:
    with socket.socket() as sock, pytest.raises(RuntimeError, match="network"):
        getattr(sock, method)(("192.0.2.1", 9))


def test_tests_cannot_send_datagrams() -> None:
    with socket.socket(type=socket.SOCK_DGRAM) as sock, pytest.raises(RuntimeError):
        sock.sendto(b"x", ("192.0.2.1", 9))
