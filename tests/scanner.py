"""Small standard-library secret scan of files that are tracked or could be committed."""

import re
import shutil
import subprocess
from collections.abc import Iterable
from pathlib import Path

PATTERNS = {
    "private-key": r"-----BEGIN [A-Z ]*PRIVATE KEY-----",
    "aws-access-key": r"AKIA[0-9A-Z]{16}",
    "github-token": r"gh[pousr]_[A-Za-z0-9]{36,}",
    "github-fine-grained": r"github_pat_[A-Za-z0-9_]{22,}",
    "anthropic-or-openai-key": r"sk-(?:ant-|proj-)?[A-Za-z0-9_-]{32,}",
    "google-api-key": r"AIza[0-9A-Za-z_-]{35}",
    "google-oauth-token": r"ya29\.[0-9A-Za-z_-]{30,}",
    "slack-token": r"xox[abprs]-[0-9A-Za-z-]{10,}",
    "telegram-bot-token": r"\b\d{8,10}:[A-Za-z0-9_-]{35}\b",
    "assigned-secret": (
        r"(?i)(?:api[_-]?key|secret|token|password)\s*[:=]\s*['\"][A-Za-z0-9+/_-]{12,}['\"]"
    ),
}
_COMPILED = {name: re.compile(pattern) for name, pattern in PATTERNS.items()}
_FORBIDDEN_NAME = re.compile(
    r"^(\.env(\..+)?|talos\.toml|config\.toml|.+\.(pem|key|db|sqlite3?|log))$"
)


def scan_text(text: str) -> set[str]:
    return {name for name, pattern in _COMPILED.items() if pattern.search(text)}


def scan_files(root: Path, files: Iterable[Path]) -> list[str]:
    """Return findings as ``path: rule``. Matched text is never included."""
    findings: list[str] = []
    for relative in files:
        if _FORBIDDEN_NAME.match(relative.name) and relative.name != ".env.example":
            findings.append(f"{relative}: forbidden-filename")
        path = root / relative
        if path.is_symlink():
            findings.append(f"{relative}: symlink")
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            findings.append(f"{relative}: binary-file")
            continue
        findings.extend(f"{relative}: {rule}" for rule in sorted(scan_text(text)))
    return findings


def _git(root: Path, *args: str) -> subprocess.CompletedProcess[bytes]:
    git = shutil.which("git")
    if git is None:
        raise RuntimeError("git is required for the repository hygiene tests")
    return subprocess.run([git, "-C", str(root), *args], capture_output=True, check=False)  # noqa: S603


def candidate_files(root: Path) -> list[Path]:
    result = _git(root, "ls-files", "-z", "--cached", "--others", "--exclude-standard")
    if result.returncode != 0:
        raise RuntimeError("git ls-files failed; run the tests from a Git checkout")
    names = (Path(name) for name in result.stdout.decode().split("\0") if name)
    return [name for name in names if (root / name).exists() or (root / name).is_symlink()]


def is_ignored(root: Path, name: str) -> bool:
    return _git(root, "check-ignore", "--quiet", "--no-index", name).returncode == 0
