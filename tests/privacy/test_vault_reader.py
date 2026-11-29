"""Reading the synthetic vault. Delivery is the dispatcher's job."""

import pytest

from talos.errors import ContextAccessError
from talos.sentinel.roots import validate_roots
from talos.vault.gateway import VaultReader
from tests.layout import Layout
from tests.privacy.test_gateway import CONTACTS, DEADLINES, MANIFEST, copy_fixtures


def reader(layout: Layout) -> VaultReader:
    copy_fixtures(layout.vault)
    roots = validate_roots(
        code=layout.code,
        vault=layout.vault,
        state=layout.state,
        config=layout.config,
        package_dir=layout.package,
    )
    return VaultReader(roots, MANIFEST)


def test_load_returns_labelled_bytes_in_order(layout: Layout) -> None:
    items = reader(layout).load((CONTACTS, DEADLINES))
    assert [i.label for i in items] == [MANIFEST[CONTACTS], MANIFEST[DEADLINES]]
    assert items[0].content == (layout.vault / CONTACTS).read_bytes()


@pytest.mark.parametrize(
    "paths", [(), (DEADLINES,) * 33, (DEADLINES, DEADLINES)], ids=["none", "many", "repeated"]
)
def test_load_refuses_bad_batches(layout: Layout, paths: tuple[str, ...]) -> None:
    with pytest.raises(ContextAccessError):
        reader(layout).load(paths)


def test_load_refuses_unlisted_files(layout: Layout) -> None:
    with pytest.raises(ContextAccessError, match="not listed"):
        reader(layout).load(("university/extra.md",))
