"""Validation that code, vault, state and configuration live in separate places.

This is a startup check of the filesystem layout. It is NOT operating-system isolation:
it does not stop any process running as the same user from reading these directories.
"""

import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path

from talos.errors import StorageRootError

_PRIVATE = ("vault", "state", "config")
_REMOTE_SECTION = re.compile(r"\[\s*(remote|include|includeif|url)\b", re.IGNORECASE)
_REMOTE_KEY = re.compile(
    r"(^|\])\s*(url|remote|pushremote|pushdefault)\s*=", re.IGNORECASE | re.MULTILINE
)

Identity = tuple[int, int]


@dataclass(frozen=True)
class StorageRoots:
    """Roots that passed ``validate_roots``. Construct only through that function."""

    code: Path
    vault: Path
    state: Path
    config: Path


def validate_roots(
    *,
    code: Path,
    vault: Path,
    state: Path,
    config: Path,
    package_dir: Path,
    uid: int | None = None,
) -> StorageRoots:
    """Fail closed unless all four roots are real, owned, restricted and disjoint.

    Error messages name the role, never the path.
    """
    owner = os.getuid() if uid is None else uid
    roots = {"code": code, "vault": vault, "state": state, "config": config}
    try:
        for role, path in roots.items():
            _check_directory(role, path, owner)
        _check_disjoint(roots)
        if _identity(code) not in _chain(package_dir):
            raise StorageRootError("code root: does not contain the running package")
        _check_no_git("state", state)
        _check_no_git("config", config)
        _check_vault_git(vault)
    except OSError:
        raise StorageRootError("storage roots could not be inspected") from None
    return StorageRoots(**roots)


def _check_directory(role: str, path: Path, owner: int) -> None:
    if not path.is_absolute():
        raise StorageRootError(f"{role} root: must be an absolute path")
    if not os.path.lexists(path):
        raise StorageRootError(f"{role} root: does not exist")
    if os.path.realpath(path) != str(path):
        raise StorageRootError(
            f"{role} root: must not be a symlink, have a symlinked parent or contain '..'"
        )
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode):
        raise StorageRootError(f"{role} root: must be a directory")
    if info.st_uid != owner:
        raise StorageRootError(f"{role} root: must be owned by the user running TALOS")
    if role in _PRIVATE and info.st_mode & 0o077:
        raise StorageRootError(f"{role} root: permissions must deny group and others (0700)")
    if info.st_mode & 0o022:
        raise StorageRootError(f"{role} root: must not be writable by group or others")


def _identity(path: Path) -> Identity:
    info = path.stat()
    return info.st_dev, info.st_ino


def _chain(path: Path) -> set[Identity]:
    """Identities of a path and all its parents. Defeats case and mount aliases."""
    resolved = path.resolve(strict=True)
    return {_identity(p) for p in (resolved, *resolved.parents)}


def _check_disjoint(roots: dict[str, Path]) -> None:
    names = list(roots)
    for index, first in enumerate(names):
        for second in names[index + 1 :]:
            if _identity(roots[first]) in _chain(roots[second]) or _identity(
                roots[second]
            ) in _chain(roots[first]):
                raise StorageRootError(f"{first} root and {second} root overlap")


def _looks_bare(path: Path) -> bool:
    return (path / "HEAD").is_file() and (path / "objects").is_dir() and (path / "refs").is_dir()


def _inside_worktree(paths: tuple[Path, ...]) -> bool:
    return any(os.path.lexists(p / ".git") for p in paths)


def _inside_repository(paths: tuple[Path, ...]) -> bool:
    return _inside_worktree(paths) or any(_looks_bare(p) for p in paths)


def _check_no_git(role: str, path: Path) -> None:
    if _inside_repository((path, *path.parents)):
        raise StorageRootError(f"{role} root: must not be inside or be a Git repository")


def _check_vault_git(vault: Path) -> None:
    # The vault may keep its own worktree history, so only its parents are checked for that.
    if _inside_repository(tuple(vault.parents)) or _looks_bare(vault):
        raise StorageRootError("vault root: must not be nested in or be a bare Git repository")
    git = vault / ".git"
    if not os.path.lexists(git):
        return
    if git.is_symlink() or not git.is_dir() or os.path.lexists(git / "commondir"):
        raise StorageRootError("vault root: Git metadata must be a plain local directory")
    for name in ("config", "config.worktree"):
        file = git / name
        if not os.path.lexists(file):
            continue
        if file.is_symlink() or not file.is_file():
            raise StorageRootError("vault root: Git config must be a regular file")
        text = file.read_text(encoding="utf-8", errors="replace")
        if _REMOTE_SECTION.search(text) or _REMOTE_KEY.search(text):
            raise StorageRootError("vault root: Git history must have no remote or include")
    for legacy in ("remotes", "branches"):
        directory = git / legacy
        if directory.is_dir() and any(directory.iterdir()):
            raise StorageRootError("vault root: Git history must have no remote")
