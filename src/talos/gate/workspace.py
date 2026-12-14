"""The owner's private draft workspace and its Git checkpoints (D-053, R1, F4).

Each goal has its own directory under ``<state>/workspace``; only a goal whose checkpoints the
owner authorized is a Git repository. Git runs as a fixed argument list with no shell, a
timeout and a minimal environment, ignores hooks, signing and fsmonitor, may not use any
transport, and refuses to commit to a repository that has a remote, include, filter or diff
configuration or attribute files. A commit is built with plumbing from the stored bytes and
a temporary index, so it never reads or changes the owner's working files or index.

Git checkpoints are recovery tools, not a security boundary.
"""

import os
import re
import shutil
import stat
import subprocess
import tempfile
from pathlib import Path

from talos.errors import StateError, WorkspaceError
from talos.state_guard import require_no_nested_mounts

_ID = re.compile(r"[0-9a-f]{32}")
_ZERO = "0" * 40
_OPTIONS = (
    "--no-pager",
    "-c",
    "core.hooksPath=/dev/null",
    "-c",
    "commit.gpgsign=false",
    "-c",
    "core.fsmonitor=false",
    "-c",
    "protocol.allow=never",
)
_REFUSED_PREFIXES = ("remote.", "include.", "includeif.", "filter.", "diff.")
_NAME = "TALOS"
_EMAIL = "talos@localhost"
HOME = ".home"
"""An empty directory under the workspace root that Git sees as ``HOME``."""


def find_git() -> Path | None:
    found = shutil.which("git")
    return None if found is None else Path(found)


class GitRunner:
    def __init__(self, executable: Path, timeout: float = 20.0) -> None:
        self._executable = executable
        self._timeout = timeout

    def init(self, directory: Path) -> None:
        if not (directory / ".git").is_dir():
            self._run(directory, ["init", "--quiet", "--initial-branch=main", str(directory)])

    def require_safe(self, directory: Path) -> None:
        """Refuse a repository TALOS must not commit to."""
        if not (directory / ".git").is_dir():
            raise WorkspaceError("the goal's checkpoint repository is missing")
        listing = self._run(directory, ["config", "--local", "--list", "-z"]).decode(
            "utf-8", "replace"
        )
        for entry in listing.split("\0"):
            key = entry.split("\n", 1)[0].lower()
            if key == "core.sharedrepository":
                raise WorkspaceError("shared Git repositories cannot hold private checkpoints")
            if key.startswith(_REFUSED_PREFIXES):
                raise WorkspaceError(
                    "the repository has a remote, include, filter or diff setting:"
                    " TALOS will not commit to it"
                )
        if (directory / ".git" / "info" / "attributes").exists() or any(
            path.name == ".gitattributes"
            for path in directory.rglob(".gitattributes")
            if ".git" not in path.relative_to(directory).parts[:1]
        ):
            raise WorkspaceError("the repository has attribute files: TALOS will not commit to it")

    def commit_bytes(self, directory: Path, name: str, data: bytes, message: str) -> str:
        """Commit ``data`` as ``name`` on ``main`` without touching the working tree or the
        owner's index. Fails, and changes no ref, if ``main`` moved meanwhile."""
        self.require_safe(directory)
        blob = self._text(directory, ["hash-object", "-w", "--no-filters", "--stdin"], data)
        found = self._run(
            directory, ["rev-parse", "--verify", "--quiet", "refs/heads/main"], allow_failure=True
        )
        old = found.decode().strip()
        with tempfile.TemporaryDirectory(prefix="talos-index-") as private:
            index = {"GIT_INDEX_FILE": str(Path(private) / "index")}
            if old:
                self._run(directory, ["read-tree", old], extra=index)
            self._run(
                directory,
                ["update-index", "--add", "--cacheinfo", f"100644,{blob},{name}"],
                extra=index,
            )
            tree = self._text(directory, ["write-tree"], extra=index)
        parents = ["-p", old] if old else []
        commit = self._text(directory, ["commit-tree", tree, *parents], message.encode())
        self._run(directory, ["update-ref", "refs/heads/main", commit, old or _ZERO])
        return commit

    # -- running --------------------------------------------------------------------------

    def _text(
        self,
        directory: Path,
        arguments: list[str],
        data: bytes | None = None,
        *,
        extra: dict[str, str] | None = None,
    ) -> str:
        out = self._run(directory, arguments, data=data, extra=extra).decode().strip()
        if not re.fullmatch(r"[0-9a-f]{40}", out):
            raise WorkspaceError(f"git {arguments[0]} gave an unexpected answer")
        return out

    def _run(
        self,
        directory: Path,
        arguments: list[str],
        *,
        data: bytes | None = None,
        extra: dict[str, str] | None = None,
        allow_failure: bool = False,
    ) -> bytes:
        home = directory.parent / HOME
        home.mkdir(mode=0o700, exist_ok=True)
        environment = {
            "PATH": os.environ.get("PATH", os.defpath),
            "LC_ALL": "C",
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": "/dev/null",
            "GIT_TERMINAL_PROMPT": "0",
            "HOME": str(home),
            "GIT_DIR": str(directory / ".git"),
            "GIT_WORK_TREE": str(directory),
            "GIT_AUTHOR_NAME": _NAME,
            "GIT_AUTHOR_EMAIL": _EMAIL,
            "GIT_COMMITTER_NAME": _NAME,
            "GIT_COMMITTER_EMAIL": _EMAIL,
            **(extra or {}),
        }
        try:
            finished = subprocess.run(  # noqa: S603 - fixed argument list, no shell
                [str(self._executable), *_OPTIONS, *arguments],
                cwd=directory,
                env=environment,
                input=data if data is not None else b"",
                capture_output=True,
                timeout=self._timeout,
                check=False,
                umask=0o077,  # the child only: git creates owner-only files and directories
            )
        except (OSError, subprocess.TimeoutExpired):
            raise WorkspaceError(f"git {arguments[0]} did not finish") from None
        if finished.returncode != 0 and not allow_failure:
            raise WorkspaceError(f"git {arguments[0]} failed")
        return finished.stdout if finished.returncode == 0 else b""


class Workspace:
    def __init__(self, root: Path, git: GitRunner | None) -> None:
        self.root = root
        self.git = git

    def goal_dir(self, goal_id: str) -> Path:
        """The goal's directory, which may not exist yet. Refuses anything that is not an id,
        any symbolic link on the way and anything outside the root."""
        if not _ID.fullmatch(goal_id):
            raise WorkspaceError("a workspace path needs a goal id")
        directory = self.root / goal_id
        for path in (self.root.parent, self.root, directory):
            if path.is_symlink():
                raise WorkspaceError("the workspace path contains a symbolic link")
        if directory.exists() and not directory.resolve().is_relative_to(self.root.resolve()):
            raise WorkspaceError("the workspace path leaves the workspace")
        return directory

    def draft_path(self, goal_id: str, task_id: str, json: bool) -> Path:
        if not _ID.fullmatch(task_id):
            raise WorkspaceError("a workspace path needs a task id")
        path = self.goal_dir(goal_id) / f"{task_id}.{'json' if json else 'md'}"
        if path.is_symlink():
            raise WorkspaceError("the draft file is a symbolic link")
        return path

    def ensure(self, goal_id: str) -> Path:
        directory = self.goal_dir(goal_id)
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        directory.mkdir(mode=0o700, exist_ok=True)
        return self.goal_dir(goal_id)

    def read(self, path: Path) -> bytes | None:
        """A draft file's bytes, read once without following links; ``None`` if absent."""
        try:
            descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        except FileNotFoundError:
            return None
        except OSError:
            raise WorkspaceError("the draft file could not be opened") from None
        with os.fdopen(descriptor, "rb") as handle:
            return handle.read()

    def write(self, path: Path, data: bytes) -> None:
        """Replace the file at once: a new private file next to it, then a rename."""
        temporary = path.with_name(f".{path.name}.talos-tmp")
        temporary.unlink(missing_ok=True)
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        temporary.replace(path)

    def repair_permissions(self, goal_id: str) -> int:
        """Make a goal directory created before owner-only Git files owner-only: remove group
        and other permissions from every entry, keeping owner bits, contents and history.
        Everything is checked first; a link, another user's entry or anything but a file or
        directory changes nothing. Returns the number of entries changed."""
        directory = self.goal_dir(goal_id)
        try:
            require_no_nested_mounts(self.root.parent)
            return self._repair_tree(directory)
        except StateError:
            raise WorkspaceError("workspace mount inventory could not be cleared") from None
        except OSError:
            raise WorkspaceError(
                "workspace repair could not inspect or update every entry"
            ) from None

    def _repair_tree(self, directory: Path) -> int:
        device = self.root.parent.stat().st_dev
        if not self.root.exists():
            return 0
        if self.root.is_mount() or self.root.lstat().st_dev != device:
            raise WorkspaceError("the workspace is mounted outside the state filesystem")
        try:
            directory.lstat()
        except FileNotFoundError:
            return 0
        changes: list[tuple[Path, os.stat_result]] = []
        pending = [directory]
        while pending:
            path = pending.pop()
            info = path.lstat()
            if stat.S_ISLNK(info.st_mode):
                raise WorkspaceError("the workspace holds a symbolic link: nothing was changed")
            if info.st_dev != device or path.is_mount():
                raise WorkspaceError("the workspace holds a mount: nothing was changed")
            if info.st_uid != os.getuid():
                raise WorkspaceError("the workspace holds another user's entry: nothing changed")
            if info.st_mode & 0o7000:
                raise WorkspaceError("the workspace has special permissions: nothing was changed")
            if stat.S_ISDIR(info.st_mode):
                pending.extend(path.iterdir())
            elif path == directory or not stat.S_ISREG(info.st_mode):
                raise WorkspaceError("the workspace holds a special file: nothing was changed")
            elif info.st_nlink != 1:
                raise WorkspaceError("the workspace holds a hard link: nothing was changed")
            if info.st_mode & 0o077:
                changes.append((path, info))
        for path, before in changes:
            flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
            if stat.S_ISDIR(before.st_mode):
                flags |= os.O_DIRECTORY
            descriptor = os.open(path, flags)
            try:
                current = os.fstat(descriptor)
                if (
                    not os.path.samestat(before, current)
                    or current.st_uid != before.st_uid
                    or current.st_nlink != before.st_nlink
                    or current.st_mode != before.st_mode
                ):
                    raise WorkspaceError("the workspace changed during the repair")
                os.fchmod(descriptor, before.st_mode & 0o700)
            finally:
                os.close(descriptor)
        return len(changes)

    def remove_goal_dir(self, goal_id: str) -> None:
        """Idempotently remove one goal directory. Refuse symlinks and any path outside root."""
        directory = self.goal_dir(goal_id)
        if not directory.exists():
            return
        if directory.is_symlink():
            raise WorkspaceError("the workspace goal directory is a symbolic link")
        if not directory.resolve().is_relative_to(self.root.resolve()):
            raise WorkspaceError("the workspace goal directory leaves the workspace")
        shutil.rmtree(directory)
