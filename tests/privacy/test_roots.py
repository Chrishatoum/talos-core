import os
from pathlib import Path

import pytest

from talos.errors import StorageRootError
from talos.sentinel.roots import StorageRoots, validate_roots
from tests.layout import Layout, make_dir

PRIVATE = ["vault", "state", "config"]
ROLES = ["code", *PRIVATE]


def check(
    layout: Layout, overrides: dict[str, Path] | None = None, uid: int | None = None
) -> StorageRoots:
    paths = {**layout.roots(), **(overrides or {})}
    return validate_roots(
        code=paths["code"],
        vault=paths["vault"],
        state=paths["state"],
        config=paths["config"],
        package_dir=layout.package,
        uid=uid,
    )


def test_separate_private_roots_are_accepted(layout: Layout) -> None:
    assert check(layout).vault == layout.vault


@pytest.mark.parametrize("role", ROLES)
def test_relative_root_is_rejected(layout: Layout, role: str) -> None:
    with pytest.raises(StorageRootError, match=rf"{role} root.*absolute"):
        check(layout, {role: Path("relative/dir")})


@pytest.mark.parametrize("role", ROLES)
def test_missing_root_is_rejected(layout: Layout, role: str) -> None:
    with pytest.raises(StorageRootError, match=rf"{role} root.*does not exist"):
        check(layout, {role: layout.base / "absent"})


def test_file_as_root_is_rejected(layout: Layout) -> None:
    target = layout.base / "file"
    target.write_text("x")
    with pytest.raises(StorageRootError, match=r"state root.*directory"):
        check(layout, {"state": target})


@pytest.mark.parametrize("first", ROLES)
@pytest.mark.parametrize("second", ROLES)
def test_identical_roots_are_rejected(layout: Layout, first: str, second: str) -> None:
    if first == second:
        return
    with pytest.raises(StorageRootError):
        check(layout, {first: layout.roots()[second]})


@pytest.mark.parametrize("outer", ROLES)
@pytest.mark.parametrize("inner", PRIVATE)
def test_nested_roots_are_rejected(layout: Layout, outer: str, inner: str) -> None:
    if outer == inner:
        return
    nested = make_dir(layout.roots()[outer] / "nested")
    with pytest.raises(StorageRootError, match="overlap"):
        check(layout, {inner: nested})


def test_symlink_root_is_rejected(layout: Layout) -> None:
    link = layout.base / "link"
    link.symlink_to(layout.state)
    with pytest.raises(StorageRootError, match=r"state root.*symlink"):
        check(layout, {"state": link})


def test_symlinked_parent_is_rejected(layout: Layout) -> None:
    link = layout.base / "link"
    link.symlink_to(layout.code)
    make_dir(layout.code / "hidden-state")
    with pytest.raises(StorageRootError, match="symlink"):
        check(layout, {"state": link / "hidden-state"})


def test_dotdot_alias_is_rejected(layout: Layout) -> None:
    with pytest.raises(StorageRootError):
        check(layout, {"state": layout.state / ".." / "talos-vault"})


def test_case_alias_of_another_root_is_rejected(layout: Layout) -> None:
    alias = layout.base / "TALOS-VAULT"
    if not alias.exists():
        pytest.skip("filesystem is case sensitive")
    with pytest.raises(StorageRootError, match="overlap"):
        check(layout, {"state": alias})


@pytest.mark.parametrize("role", PRIVATE)
@pytest.mark.parametrize("mode", [0o750, 0o705, 0o770, 0o701])
def test_private_root_with_group_or_other_access_is_rejected(
    layout: Layout, role: str, mode: int
) -> None:
    layout.roots()[role].chmod(mode)
    with pytest.raises(StorageRootError, match=rf"{role} root.*permissions"):
        check(layout)


def test_code_root_writable_by_others_is_rejected(layout: Layout) -> None:
    layout.code.chmod(0o775)
    with pytest.raises(StorageRootError, match=r"code root.*writable"):
        check(layout)


def test_root_owned_by_another_user_is_rejected(layout: Layout) -> None:
    with pytest.raises(StorageRootError, match="owned"):
        check(layout, uid=os.getuid() + 1)


def test_code_root_must_contain_the_running_package(layout: Layout) -> None:
    decoy = make_dir(layout.base / "decoy", 0o755)
    with pytest.raises(StorageRootError, match=r"code root.*running package"):
        check(layout, {"code": decoy})


@pytest.mark.parametrize("role", PRIVATE)
def test_private_root_inside_a_git_worktree_is_rejected(layout: Layout, role: str) -> None:
    repo = make_dir(layout.base / "other-repo")
    make_dir(repo / ".git")
    inner = make_dir(repo / "data")
    with pytest.raises(StorageRootError, match=rf"{role} root.*Git"):
        check(layout, {role: inner})


@pytest.mark.parametrize("role", ["state", "config"])
def test_state_and_config_must_not_be_repositories(layout: Layout, role: str) -> None:
    make_dir(layout.roots()[role] / ".git")
    with pytest.raises(StorageRootError, match=rf"{role} root.*Git"):
        check(layout)


def git_dir(vault: Path, config: str = "[core]\n\tbare = false\n") -> Path:
    directory = make_dir(vault / ".git")
    (directory / "config").write_text(config)
    return directory


def test_vault_may_keep_local_only_history(layout: Layout) -> None:
    git_dir(layout.vault)
    check(layout)


@pytest.mark.parametrize(
    "config",
    [
        '[remote "origin"]\n\turl = https://example.invalid/x.git\n',
        '[REMOTE "origin"]\n',
        "[remote.origin]\n",
        '[branch "main"]\n\tremote = https://example.invalid/x.git\n',
        '[branch "main"] pushRemote = elsewhere\n',
        "[remote]\n\tpushDefault = elsewhere\n",
        "[include]\n\tpath = /tmp/extra\n",
        '[includeIf "gitdir:/"]\n\tpath = /tmp/extra\n',
        '[url "https://example.invalid/"]\n\tinsteadOf = x:\n',
    ],
)
def test_vault_with_a_remote_or_include_is_rejected(layout: Layout, config: str) -> None:
    git_dir(layout.vault, config)
    with pytest.raises(StorageRootError, match=r"vault root.*remote"):
        check(layout)


def test_vault_worktree_config_is_inspected(layout: Layout) -> None:
    (git_dir(layout.vault) / "config.worktree").write_text('[remote "x"]\n')
    with pytest.raises(StorageRootError, match="remote"):
        check(layout)


@pytest.mark.parametrize("legacy", ["remotes", "branches"])
def test_vault_legacy_remote_files_are_rejected(layout: Layout, legacy: str) -> None:
    directory = make_dir(git_dir(layout.vault) / legacy)
    (directory / "origin").write_text("URL: https://example.invalid/x.git\n")
    with pytest.raises(StorageRootError, match="remote"):
        check(layout)


def test_vault_git_indirection_is_rejected(layout: Layout) -> None:
    (layout.vault / ".git").write_text("gitdir: /somewhere/else\n")
    with pytest.raises(StorageRootError, match=r"vault root.*Git"):
        check(layout)


def test_vault_commondir_indirection_is_rejected(layout: Layout) -> None:
    (git_dir(layout.vault) / "commondir").write_text("/somewhere/else\n")
    with pytest.raises(StorageRootError, match=r"vault root.*Git"):
        check(layout)


@pytest.mark.parametrize("role", PRIVATE)
def test_bare_repository_as_private_root_is_rejected(layout: Layout, role: str) -> None:
    root = layout.roots()[role]
    (root / "HEAD").write_text("ref: refs/heads/main\n")
    make_dir(root / "objects")
    make_dir(root / "refs")
    with pytest.raises(StorageRootError, match=rf"{role} root.*Git"):
        check(layout)


@pytest.mark.parametrize("role", PRIVATE)
@pytest.mark.parametrize("depth", ["data", "objects/data"])
def test_private_root_inside_a_bare_repository_is_rejected(
    layout: Layout, role: str, depth: str
) -> None:
    repo = make_dir(layout.base / "bare.git")
    (repo / "HEAD").write_text("ref: refs/heads/main\n")
    make_dir(repo / "objects")
    make_dir(repo / "refs")
    inner = make_dir(repo / depth)
    with pytest.raises(StorageRootError, match=rf"{role} root.*Git"):
        check(layout, {role: inner})


def test_error_messages_do_not_contain_paths(layout: Layout) -> None:
    layout.state.chmod(0o755)
    with pytest.raises(StorageRootError) as caught:
        check(layout)
    assert str(layout.base) not in str(caught.value)
