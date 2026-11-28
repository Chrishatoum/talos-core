import os
from collections.abc import Callable
from pathlib import Path

import pytest

from talos.config import load_installation
from talos.errors import ConfigError, StorageRootError
from tests.layout import Layout


def test_valid_configuration_loads(layout: Layout) -> None:
    installation = load_installation(layout.write_config(), package_dir=layout.package)
    assert installation.config.domains == {"university"}
    assert installation.roots.vault == layout.vault


@pytest.mark.parametrize(
    ("mutate", "expected"),
    [
        (lambda t: t.replace("schema_version = 1\n", ""), "schema_version"),
        (lambda t: t.replace("schema_version = 1", "schema_version = 2"), "schema_version"),
        (lambda t: t.replace("schema_version = 1", 'schema_version = "1"'), "schema_version"),
        (lambda t: t.replace('domains = ["university"]', 'domains = ["*"]'), "domains"),
        (lambda t: t.replace('domains = ["university"]', 'domains = "university"'), "domains"),
        (lambda t: t.replace('categories = ["deadlines"]\n', ""), "categories"),
        (lambda t: "surprise = 1\n" + t, "top level: unknown key"),
        (lambda t: t + 'extra = "/x"\n', "storage: unknown key"),
        (lambda t: "\n".join(x for x in t.splitlines() if "state =" not in x), "storage.state"),
        (lambda t: t.replace("[storage]", "[storage"), "TOML.*line"),
    ],
)
def test_invalid_configuration_names_the_problem(
    layout: Layout, mutate: Callable[[str], str], expected: str
) -> None:
    path = layout.write_config(mutate(layout.config_text()))
    with pytest.raises(ConfigError, match=expected):
        load_installation(path, package_dir=layout.package)


@pytest.mark.parametrize("section", ["destinations", "policy", "grants"])
def test_configuration_cannot_define_destinations_or_loosen_policy(
    layout: Layout, section: str
) -> None:
    path = layout.write_config(layout.config_text() + f"\n[{section}]\nallow = true\n")
    with pytest.raises(ConfigError, match="top level: unknown key"):
        load_installation(path, package_dir=layout.package)


@pytest.mark.parametrize(
    "text",
    [
        'schema_version = "CANARY"\n',
        'domains = ["CANARY SECRET"]\n',
        "broken CANARY\n",
        '[storage]\ncode = "CANARY"\n',
    ],
)
def test_errors_never_echo_values(layout: Layout, text: str) -> None:
    with pytest.raises(ConfigError) as caught:
        load_installation(layout.write_config(text), package_dir=layout.package)
    assert "CANARY" not in str(caught.value)
    assert caught.value.__suppress_context__


@pytest.mark.parametrize("field", ["domains", "categories"])
@pytest.mark.parametrize(
    "entries",
    ['[["CANARY"]]', '[{ name = "CANARY" }]', '["ok", ["CANARY"]]', "[1]", "{ CANARY = 1 }"],
)
def test_malformed_registry_shapes_are_reported(layout: Layout, field: str, entries: str) -> None:
    lines = layout.config_text().splitlines()
    text = "\n".join(f"{field} = {entries}" if x.startswith(f"{field} =") else x for x in lines)
    with pytest.raises(ConfigError, match=field) as caught:
        load_installation(layout.write_config(text), package_dir=layout.package)
    assert "CANARY" not in str(caught.value)


@pytest.mark.parametrize(
    "mutate",
    [
        lambda t: "CANARY = 1\n" + t,
        lambda t: '"CANARY.with.dots" = 1\n' + t,
        lambda t: t + 'CANARY = "/x"\n',
        lambda t: t + "[CANARY]\n",
        lambda t: t + "[storage.CANARY]\n",
    ],
)
def test_errors_never_echo_unknown_keys(layout: Layout, mutate: Callable[[str], str]) -> None:
    path = layout.write_config(mutate(layout.config_text()))
    with pytest.raises(ConfigError, match="unknown key") as caught:
        load_installation(path, package_dir=layout.package)
    assert "CANARY" not in str(caught.value)


def test_missing_file(layout: Layout) -> None:
    with pytest.raises(ConfigError, match="not found"):
        load_installation(layout.config / "absent.toml", package_dir=layout.package)


@pytest.mark.parametrize("mode", [0o640, 0o604, 0o660])
def test_config_file_must_be_private(layout: Layout, mode: int) -> None:
    path = layout.write_config()
    path.chmod(mode)
    with pytest.raises(ConfigError, match="permissions"):
        load_installation(path, package_dir=layout.package)


def test_config_file_must_not_be_a_symlink(layout: Layout) -> None:
    real = layout.write_config()
    link = layout.config / "link.toml"
    link.symlink_to(real)
    with pytest.raises(ConfigError, match="symlink"):
        load_installation(link, package_dir=layout.package)


def test_config_file_must_live_in_the_config_root(layout: Layout) -> None:
    outside = layout.state / "talos.toml"
    outside.write_text(layout.config_text())
    outside.chmod(0o600)
    with pytest.raises(ConfigError, match="config root"):
        load_installation(outside, package_dir=layout.package)


def test_oversized_file_is_rejected(layout: Layout) -> None:
    path = layout.write_config("#" * 70_000)
    with pytest.raises(ConfigError, match="too large"):
        load_installation(path, package_dir=layout.package)


def test_non_utf8_file_is_rejected(layout: Layout) -> None:
    path = layout.write_config()
    path.write_bytes(b"\xff\xfe")
    with pytest.raises(ConfigError, match="UTF-8"):
        load_installation(path, package_dir=layout.package)


def test_unsafe_roots_are_rejected_through_config(layout: Layout) -> None:
    path = layout.write_config(layout.config_text(vault=layout.code))
    with pytest.raises(StorageRootError):
        load_installation(path, package_dir=layout.package)


def test_directory_as_config_file(layout: Layout) -> None:
    before = os.dup(0)
    os.close(before)
    target = layout.config / "folder.toml"
    target.mkdir(mode=0o700)
    with pytest.raises(ConfigError, match="regular file"):
        load_installation(target, package_dir=layout.package)
    after = os.dup(0)
    os.close(after)
    assert after == before


def test_unresolvable_home_in_a_root_is_reported(layout: Layout) -> None:
    path = layout.write_config(layout.config_text(vault="~no-such-user-talos/vault"))
    with pytest.raises(ConfigError, match=r"storage\.vault"):
        load_installation(path, package_dir=layout.package)


def test_unresolvable_home_in_the_config_path_is_reported(layout: Layout) -> None:
    with pytest.raises(ConfigError, match="home directory"):
        load_installation(Path("~no-such-user-talos/talos.toml"), package_dir=layout.package)
