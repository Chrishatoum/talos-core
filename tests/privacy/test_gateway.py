"""The only path from the vault to a destination. All data here is synthetic."""

import os
import shutil
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path

import pytest

from talos.errors import ContextAccessError
from talos.models import Classification, ContentLabel, Purpose, TaskScope
from talos.sentinel.authorizer import DisclosureAuthorizer
from talos.sentinel.grants import GrantStore
from talos.sentinel.policy import ReasonCode
from talos.sentinel.roots import validate_roots
from talos.vault.gateway import MAX_FILE_BYTES, MAX_ITEMS, ContextGateway, DisclosureDeniedError
from tests.builders import CLOUD, CLOUD_2, LOCAL, NOW, REGISTRY, TELEGRAM, exact, label, standing
from tests.fakes.recipient import FakeRecipient
from tests.layout import Layout

FIXTURES = Path(__file__).parent.parent / "fixtures" / "synthetic_vault"

DEADLINES = "university/synthetic-deadlines.md"
CONTACTS = "career/synthetic-contacts.md"
BUDGET = "finance/synthetic-budget.md"
UNLABELLED = "university/synthetic-unlabelled.md"

MANIFEST: dict[str, ContentLabel] = {
    DEADLINES: label(Classification.INTERNAL),
    CONTACTS: label(Classification.CONFIDENTIAL, ("career",), ("contacts",)),
    BUDGET: label(Classification.RESTRICTED, ("finance",), ("budget",)),
    UNLABELLED: label(None),
}
ALL_DOMAINS = TaskScope(domains=frozenset({"university", "career", "finance"}))


@dataclass
class World:
    vault: Path
    outside: Path
    store: GrantStore
    recipients: dict[str, FakeRecipient]
    gateway: ContextGateway

    def deliver(
        self,
        *paths: str,
        to: str = CLOUD.destination_id,
        purpose: Purpose = Purpose.EXECUTION,
        scope: TaskScope = ALL_DOMAINS,
    ) -> object:
        return self.gateway.deliver(paths, destination_id=to, purpose=purpose, scope=scope)

    def nothing_sent(self) -> bool:
        return all(not r.received for r in self.recipients.values())


def copy_fixtures(vault: Path) -> None:
    shutil.copytree(FIXTURES, vault, dirs_exist_ok=True)
    vault.chmod(0o700)  # copytree copies the source directory mode


def build(layout: Layout, manifest: dict[str, ContentLabel] = MANIFEST) -> World:
    copy_fixtures(layout.vault)
    outside = layout.base / "outside.md"
    outside.write_text("SYNTHETIC OUTSIDE CANARY\n")
    roots = validate_roots(
        code=layout.code,
        vault=layout.vault,
        state=layout.state,
        config=layout.config,
        package_dir=layout.package,
    )
    store = GrantStore()
    recipients = {d.destination_id: FakeRecipient() for d in (LOCAL, CLOUD, CLOUD_2, TELEGRAM)}
    gateway = ContextGateway(
        roots,
        manifest,
        DisclosureAuthorizer(REGISTRY, store, clock=lambda: NOW),
        recipients,
    )
    return World(layout.vault, outside, store, recipients, gateway)


@pytest.fixture
def world(layout: Layout) -> World:
    return build(layout)


def test_authorized_delivery_sends_exactly_the_requested_files(world: World) -> None:
    world.store.add(standing())
    world.deliver(DEADLINES)
    (delivered,) = world.recipients[CLOUD.destination_id].received
    assert [i.content for i in delivered] == [(world.vault / DEADLINES).read_bytes()]


def test_only_the_named_destination_receives(world: World) -> None:
    world.deliver(DEADLINES, to=LOCAL.destination_id)
    assert world.recipients[LOCAL.destination_id].received
    assert not world.recipients[CLOUD.destination_id].received


@pytest.mark.parametrize("path", [DEADLINES, CONTACTS, BUDGET, UNLABELLED])
@pytest.mark.parametrize("to", [CLOUD.destination_id, TELEGRAM.destination_id])
def test_private_files_are_not_sent_without_grants(world: World, path: str, to: str) -> None:
    with pytest.raises(DisclosureDeniedError):
        world.deliver(path, to=to)
    assert world.nothing_sent()


@pytest.mark.parametrize("path", [BUDGET, UNLABELLED])
def test_restricted_and_unclassified_stay_local(world: World, path: str) -> None:
    with pytest.raises(DisclosureDeniedError) as caught:
        world.deliver(path)
    assert caught.value.decision.reason is ReasonCode.LOCAL_ONLY
    world.deliver(path, to=LOCAL.destination_id)


def test_local_only_denial_does_not_fall_back(world: World) -> None:
    for destination in (CLOUD, CLOUD_2):
        with pytest.raises(DisclosureDeniedError):
            world.deliver(BUDGET, to=destination.destination_id)
    assert world.nothing_sent()


def test_unauthorized_domain_is_denied(world: World) -> None:
    scope = TaskScope(domains=frozenset({"university"}))
    with pytest.raises(DisclosureDeniedError) as caught:
        world.deliver(BUDGET, to=LOCAL.destination_id, scope=scope)
    assert caught.value.decision.reason is ReasonCode.DOMAIN_OUT_OF_SCOPE
    assert world.nothing_sent()


def test_editing_a_file_invalidates_its_approval(world: World) -> None:
    original = (world.vault / CONTACTS).read_bytes()
    world.store.add(exact(sha256(original).hexdigest(), domain="career", category="contacts"))
    (world.vault / CONTACTS).write_bytes(original + b"added later\n")
    with pytest.raises(DisclosureDeniedError):
        world.deliver(CONTACTS)
    assert world.nothing_sent()
    (world.vault / CONTACTS).write_bytes(original)
    world.deliver(CONTACTS)
    with pytest.raises(DisclosureDeniedError):
        world.deliver(CONTACTS)


def test_reviewer_needs_its_own_authorization(world: World) -> None:
    world.store.add(standing())
    world.deliver(DEADLINES)
    with pytest.raises(DisclosureDeniedError):
        world.deliver(DEADLINES, to=CLOUD_2.destination_id, purpose=Purpose.REVIEW)
    assert not world.recipients[CLOUD_2.destination_id].received


def test_revocation_applies_to_the_next_transfer(world: World) -> None:
    world.store.add(standing())
    world.deliver(DEADLINES)
    world.store.revoke("s1")
    with pytest.raises(DisclosureDeniedError):
        world.deliver(DEADLINES)
    assert len(world.recipients[CLOUD.destination_id].received) == 1


def test_one_blocked_file_blocks_the_batch(world: World) -> None:
    world.store.add(standing())
    with pytest.raises(DisclosureDeniedError):
        world.deliver(DEADLINES, BUDGET)
    assert world.nothing_sent()


@pytest.mark.parametrize("to", [CLOUD.destination_id, LOCAL.destination_id])
def test_repeated_path_is_refused_and_spends_nothing(world: World, to: str) -> None:
    digest = sha256((world.vault / CONTACTS).read_bytes()).hexdigest()
    for grant_id in ("e1", "e2"):
        world.store.add(exact(digest, grant_id=grant_id, domain="career", category="contacts"))
    with pytest.raises(ContextAccessError, match="more than once"):
        world.deliver(CONTACTS, CONTACTS, to=to)
    assert world.nothing_sent()
    assert len(world.store.usable()) == 2


def test_identical_files_each_need_their_own_single_use_grant(layout: Layout) -> None:
    copy = "career/synthetic-contacts-copy.md"
    world = build(layout, {**MANIFEST, copy: MANIFEST[CONTACTS]})
    content = (world.vault / CONTACTS).read_bytes()
    (world.vault / copy).write_bytes(content)
    digest = sha256(content).hexdigest()
    world.store.add(exact(digest, domain="career", category="contacts"))
    with pytest.raises(DisclosureDeniedError):
        world.deliver(CONTACTS, copy)
    assert world.nothing_sent()
    world.store.add(exact(digest, grant_id="e2", domain="career", category="contacts"))
    world.deliver(CONTACTS, copy)
    assert world.store.usable() == ()


def test_failed_delivery_still_spends_the_single_use_grant(world: World) -> None:
    digest = sha256((world.vault / CONTACTS).read_bytes()).hexdigest()
    world.store.add(exact(digest, domain="career", category="contacts"))

    def explode(items: object) -> None:
        raise RuntimeError("transport failed")

    world.recipients[CLOUD.destination_id].receive = explode  # type: ignore[method-assign]
    with pytest.raises(RuntimeError):
        world.deliver(CONTACTS)
    assert world.store.usable() == ()


def test_destination_without_a_recipient_spends_nothing(world: World) -> None:
    world.store.add(standing(destination_id="unwired"))
    with pytest.raises(ContextAccessError, match="recipient"):
        world.deliver(DEADLINES, to="unwired")
    assert len(world.store.usable()) == 1


def test_unlisted_file_is_not_readable(world: World) -> None:
    (world.vault / "university" / "extra.md").write_text("SYNTHETIC")
    with pytest.raises(ContextAccessError, match="not listed"):
        world.deliver("university/extra.md", to=LOCAL.destination_id)


@pytest.mark.parametrize("count", [0, MAX_ITEMS + 1])
def test_batch_size_is_bounded(world: World, count: int) -> None:
    with pytest.raises(ContextAccessError, match="number"):
        world.deliver(*[DEADLINES] * count, to=LOCAL.destination_id)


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
        build(layout, {key: label()})


@pytest.mark.parametrize(
    ("first", "second"),
    [("university/A.md", "university/a.md"), ("university/é.md", "university/é.md")],
    ids=["case", "unicode"],
)
def test_manifest_rejects_aliasing_paths(layout: Layout, first: str, second: str) -> None:
    manifest = {first: label(Classification.PUBLIC), second: label(Classification.SECRET)}
    with pytest.raises(ContextAccessError, match="manifest"):
        build(layout, manifest)


def test_manifest_changes_after_construction_have_no_effect(layout: Layout) -> None:
    manifest = dict(MANIFEST)
    world = build(layout, manifest)
    manifest[BUDGET] = label(Classification.PUBLIC, ("finance",), ("budget",))
    with pytest.raises(DisclosureDeniedError):
        world.deliver(BUDGET)


def swap(world: World, kind: str) -> None:
    target = world.vault / DEADLINES
    if kind == "root":
        moved = world.vault.with_name("moved")
        world.vault.rename(moved)
        world.vault.symlink_to(moved)
        return
    if kind == "replaced-root":
        world.vault.rename(world.vault.with_name("moved"))
        copy_fixtures(world.vault)
        return
    if kind == "parent-symlink":
        elsewhere = world.vault.parent / "elsewhere"
        shutil.copytree(target.parent, elsewhere)
        shutil.rmtree(target.parent)
        target.parent.symlink_to(elsewhere)
        return
    target.unlink()
    if kind == "symlink-outside":
        target.symlink_to(world.outside)
    elif kind == "symlink-inside":
        target.symlink_to(world.vault / BUDGET)
    elif kind == "hardlink":
        os.link(world.outside, target)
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
def test_unsafe_files_are_never_delivered(world: World, kind: str) -> None:
    swap(world, kind)
    with pytest.raises(ContextAccessError) as caught:
        world.deliver(DEADLINES, to=LOCAL.destination_id)
    assert world.nothing_sent()
    assert "synthetic-deadlines" not in str(caught.value)


@pytest.mark.parametrize("kind", ["symlink-outside", "hardlink", "directory", "fifo"])
def test_failures_do_not_leak_descriptors(world: World, kind: str) -> None:
    before = os.dup(0)
    os.close(before)
    swap(world, kind)
    for _ in range(50):
        with pytest.raises(ContextAccessError):
            world.deliver(DEADLINES, to=LOCAL.destination_id)
    after = os.dup(0)
    os.close(after)
    assert after == before


def test_denials_do_not_log_or_report_content(
    world: World, caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str]
) -> None:
    caplog.set_level("DEBUG")
    with pytest.raises(DisclosureDeniedError) as caught:
        world.deliver(BUDGET)
    captured = capsys.readouterr()
    everything = (
        str(caught.value)
        + repr(caught.value.decision)
        + caught.value.decision.model_dump_json()
        + caplog.text
        + captured.out
        + captured.err
    )
    assert "Monthly" not in everything
    assert "synthetic-budget" not in everything
