"""Backstop scan of the checkout. It cannot prove that no secrets exist."""

from pathlib import Path

import pytest

from tests.scanner import candidate_files, is_ignored, scan_files, scan_text

REPO = Path(__file__).resolve().parents[2]

# Samples are assembled at runtime so that this file does not trigger the scanner.
SAMPLES = {
    "private-key": "-----BEGIN " + "OPENSSH PRIVATE KEY-----",
    "aws-access-key": "AKIA" + "A" * 16,
    "github-token": "ghp_" + "a" * 36,
    "github-fine-grained": "github_pat_" + "a" * 40,
    "anthropic-or-openai-key": "sk-" + "ant-" + "a" * 40,
    "google-api-key": "AIza" + "a" * 35,
    "google-oauth-token": "ya29." + "a" * 40,
    "slack-token": "xoxb-" + "1" * 12 + "-abc",
    "telegram-bot-token": "123456789:" + "A" * 35,
    "assigned-secret": "api_key = " + '"' + "q1w2e3r4t5y6u7i8" + '"',
}


@pytest.mark.parametrize(("rule", "sample"), SAMPLES.items(), ids=SAMPLES)
def test_scanner_detects(rule: str, sample: str) -> None:
    assert rule in scan_text(f"prefix {sample} suffix")


def test_scanner_ignores_ordinary_text() -> None:
    assert scan_text("The secret store refuses tokens. sha256 = " + "a" * 64) == set()


@pytest.mark.parametrize(
    "name", [".env", ".env.local", "id.pem", "state.sqlite3", "run.db", "config/talos.toml"]
)
def test_scanner_rejects_forbidden_filenames(tmp_path: Path, name: str) -> None:
    target = tmp_path / name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("")
    assert scan_files(tmp_path, [Path(name)])


def test_scanner_rejects_unreadable_binary(tmp_path: Path) -> None:
    (tmp_path / "blob.bin").write_bytes(b"\xff\xfe\x00")
    assert scan_files(tmp_path, [Path("blob.bin")])


def test_checkout_has_no_detectable_secrets() -> None:
    files = candidate_files(REPO)
    assert Path("pyproject.toml") in files, "scan did not see the repository"
    assert scan_files(REPO, files) == []


@pytest.mark.parametrize(
    "name", [".env", ".env.production", "talos.toml", "key.pem", "state.db", "talos-vault/x.md"]
)
def test_private_files_are_ignored_by_git(name: str) -> None:
    assert is_ignored(REPO, name)


def test_env_example_holds_only_the_config_pointer() -> None:
    lines = (REPO / ".env.example").read_text().splitlines()
    assignments = [line for line in lines if line and not line.startswith("#")]
    assert assignments == ["TALOS_CONFIG="]


def test_example_config_matches_the_schema() -> None:
    import tomllib

    from talos.config import Config

    Config.model_validate(tomllib.loads((REPO / "config.example.toml").read_text()))
