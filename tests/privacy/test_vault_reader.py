"""Reading the synthetic vault. Delivery is the dispatcher's job."""

import os
import shutil
from collections.abc import Mapping

import pytest

from talos.errors import ContextAccessError
from talos.models import Classification, ContentLabel
from talos.sentinel.roots import validate_roots
from talos.vault.gateway import MAX_FILE_BYTES, MAX_ITEMS, VaultReader
from tests.builders import label
from tests.dispatch_world import BUDGET, CONTACTS, DEADLINES, MANIFEST, copy_fixtures
from tests.layout import Layout


def reader(layout: Layout, manifest: Mapping[str, ContentLabel] = MANIFEST) -> VaultReader:
    copy_fixtures(layout.vault)
    roots = validate_roots(
        code=layout.code,
        vault=layout.vault,
        state=layout.state,
        config=layout.config,
        package_dir=layout.package,
    )
    return VaultReader(roots, manifest)


def test_load_returns_labelled_bytes_in_order(layout: Layout) -> None:
    items = reader(layout).load((CONTACTS, DEADLINES))
    assert [i.label for i in items] == [MANIFEST[CONTACTS], MANIFEST[DEADLINES]]
    assert items[0].content == (layout.vault / CONTACTS).read_bytes()


@pytest.mark.parametrize(
    "paths",
    [(), (DEADLINES,) * (MAX_ITEMS + 1), (DEADLINES, DEADLINES)],
    ids=["none", "many", "repeated"],
)
def test_load_refuses_bad_batches(layout: Layout, paths: tuple[str, ...]) -> None:
    with pytest.raises(ContextAccessError):
        reader(layout).load(paths)


def test_load_refuses_unlisted_files(layout: Layout) -> None:
    with pytest.raises(ContextAccessError, match="not listed"):
        reader(layout).load(("university/extra.md",))


def test_manifest_changes_after_construction_have_no_effect(layout: Layout) -> None:
    manifest = dict(MANIFEST)
    vault = reader(layout, manifest)
    manifest[BUDGET] = label(Classification.PUBLIC, ("finance",), ("budget",))
    (loaded,) = vault.load((BUDGET,))
    assert loaded.label == MANIFEST[BUDGET]


@pytest.mark.parametrize(
    "key",
    [
        "../outside.md",
        "university/../../outside.md",
        "/etc/hosts",
        "./university/a.md",
        "university//a.md",
        "university/a.md/",
        "",
        ".",
        ".git/config",
        "university/.hidden",
        "university\\a.md",
        "university/a\x00.md",
    ],
)
def test_manifest_rejects_non_canonical_paths(layout: Layout, key: str) -> None:
    with pytest.raises(ContextAccessError, match="manifest"):
        reader(layout, {key: label()})


@pytest.mark.parametrize(
    ("first", "second"),
    [("university/A.md", "university/a.md"), ("university/é.md", "university/é.md")],
    ids=["case", "unicode"],
)
def test_manifest_rejects_aliasing_paths(layout: Layout, first: str, second: str) -> None:
    manifest = {first: label(Classification.PUBLIC), second: label(Classification.SECRET)}
    with pytest.raises(ContextAccessError, match="manifest"):
        reader(layout, manifest)


def swap(layout: Layout, kind: str) -> None:
    target = layout.vault / DEADLINES
    outside = layout.base / "outside.md"
    outside.write_text("SYNTHETIC OUTSIDE CANARY\n")
    if kind == "root":
        moved = layout.vault.with_name("moved")
        layout.vault.rename(moved)
        layout.vault.symlink_to(moved)
        return
    if kind == "replaced-root":
        layout.vault.rename(layout.vault.with_name("moved"))
        copy_fixtures(layout.vault)
        return
    if kind == "parent-symlink":
        elsewhere = layout.vault.parent / "elsewhere"
        shutil.copytree(target.parent, elsewhere)
        shutil.rmtree(target.parent)
        target.parent.symlink_to(elsewhere)
        return
    target.unlink()
    if kind == "symlink-outside":
        target.symlink_to(outside)
    elif kind == "symlink-inside":
        target.symlink_to(layout.vault / BUDGET)
    elif kind == "hardlink":
        os.link(outside, target)
    elif kind == "directory":
        target.mkdir()
    elif kind == "fifo":
        os.mkfifo(target)
    elif kind == "oversized":
        target.write_bytes(b"x" * (MAX_FILE_BYTES + 1))


@pytest.mark.parametrize(
    "kind",
    [
        "root",
        "replaced-root",
        "parent-symlink",
        "symlink-outside",
        "symlink-inside",
        "hardlink",
        "directory",
        "fifo",
        "oversized",
        "missing",
    ],
)
def test_unsafe_files_are_never_loaded(layout: Layout, kind: str) -> None:
    vault = reader(layout)
    swap(layout, kind)
    with pytest.raises(ContextAccessError) as caught:
        vault.load((DEADLINES,))
    assert "synthetic-deadlines" not in str(caught.value)


@pytest.mark.parametrize("kind", ["symlink-outside", "hardlink", "directory", "fifo"])
def test_failures_do_not_leak_descriptors(layout: Layout, kind: str) -> None:
    vault = reader(layout)
    before = os.dup(0)
    os.close(before)
    swap(layout, kind)
    for _ in range(50):
        with pytest.raises(ContextAccessError):
            vault.load((DEADLINES,))
    after = os.dup(0)
    os.close(after)
    assert after == before
