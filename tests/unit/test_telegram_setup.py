"""`talos telegram setup` and reading the token file (R2, D-063). Synthetic token only."""

import os
import socket
import stat
from pathlib import Path

import pytest

from talos.command.setup import read_token, setup_telegram
from talos.errors import ConfigError

FAKE_TOKEN = "123456789:" + "S" * 35  # synthetic, shaped like a token, never valid


def private_root(tmp_path: Path) -> Path:
    root = tmp_path / "config"
    root.mkdir(mode=0o700)
    return root


def answers(*lines: str):  # type: ignore[no-untyped-def]
    queue = list(lines)
    return lambda prompt: queue.pop(0)


def test_setup_hides_the_token_and_writes_a_private_file(tmp_path: Path) -> None:
    root = private_root(tmp_path)
    prompts: list[str] = []

    def secret(prompt: str) -> str:
        prompts.append(prompt)
        return FAKE_TOKEN

    result = setup_telegram(root, read_secret=secret, read_line=answers("4242", ""))
    path = root / "telegram-token"
    assert result.token_file == path
    info = path.stat()
    assert stat.S_IMODE(info.st_mode) == 0o600 and info.st_uid == os.getuid()
    assert path.read_text() == FAKE_TOKEN + "\n"
    assert prompts and "token" in prompts[0].lower()
    assert FAKE_TOKEN not in result.config_block
    assert "allowed_user_ids = [4242]" in result.config_block
    assert "allowed_chat_ids = [4242]" in result.config_block
    assert 'transport = "simulated"' in result.config_block
    assert read_token(path) == FAKE_TOKEN


def test_setup_refuses_an_existing_file_without_replace(tmp_path: Path) -> None:
    root = private_root(tmp_path)
    setup_telegram(root, read_secret=lambda p: FAKE_TOKEN, read_line=answers("1", ""))
    with pytest.raises(ConfigError, match="exists"):
        setup_telegram(root, read_secret=lambda p: FAKE_TOKEN, read_line=answers("1", ""))
    other = "987654321:" + "T" * 35
    setup_telegram(root, read_secret=lambda p: other, read_line=answers("1", ""), replace=True)
    assert read_token(root / "telegram-token") == other


@pytest.mark.parametrize("bad", ["", "notatoken", "123:short", FAKE_TOKEN + " extra"])
def test_malformed_token_is_refused_without_echo(tmp_path: Path, bad: str) -> None:
    root = private_root(tmp_path)
    with pytest.raises(ConfigError) as caught:
        setup_telegram(root, read_secret=lambda p: bad, read_line=answers("1", ""))
    assert bad.strip() == "" or bad not in str(caught.value)
    assert not (root / "telegram-token").exists()


@pytest.mark.parametrize("user", ["0", "-5", "abc", "1.5"])
def test_ids_must_be_positive_integers(tmp_path: Path, user: str) -> None:
    root = private_root(tmp_path)
    with pytest.raises(ConfigError, match="user id"):
        setup_telegram(root, read_secret=lambda p: FAKE_TOKEN, read_line=answers(user, ""))


def test_setup_refuses_a_shared_config_root(tmp_path: Path) -> None:
    root = private_root(tmp_path)
    root.chmod(0o755)
    with pytest.raises(ConfigError, match="private"):
        setup_telegram(root, read_secret=lambda p: FAKE_TOKEN, read_line=answers("1", ""))


def test_read_token_checks_ownership_and_permissions(tmp_path: Path) -> None:
    root = private_root(tmp_path)
    path = root / "telegram-token"
    path.write_text(FAKE_TOKEN + "\n")
    path.chmod(0o644)
    with pytest.raises(ConfigError, match="0600") as caught:
        read_token(path)
    assert FAKE_TOKEN not in str(caught.value)
    path.chmod(0o600)
    link = root / "link"
    link.symlink_to(path)
    with pytest.raises(ConfigError):
        read_token(link)
    path.write_text("garbage\n")
    with pytest.raises(ConfigError) as caught:
        read_token(path)
    assert "garbage" not in str(caught.value)


def test_setup_never_contacts_telegram(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*args: object, **kwargs: object) -> None:
        raise AssertionError("no network during setup")

    monkeypatch.setattr(socket, "socket", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    setup_telegram(
        private_root(tmp_path), read_secret=lambda p: FAKE_TOKEN, read_line=answers("1", "")
    )
