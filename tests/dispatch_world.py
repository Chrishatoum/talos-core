"""A dispatcher over the synthetic vault. Everything here is fake or synthetic."""

import asyncio
import shutil
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from talos.forge.capacity import CapacityLimiter
from talos.forge.contract import Provider, ProviderReply
from talos.forge.dispatcher import Dispatcher, DispatchRequest, DispatchResult
from talos.models import Classification, ContentLabel, Purpose, TaskScope
from talos.sentinel.authorizer import DisclosureAuthorizer
from talos.sentinel.grants import GrantStore
from talos.sentinel.roots import validate_roots
from talos.vault.gateway import VaultReader
from tests.builders import CLOUD, LOCAL, NOW, REGISTRY, item, label
from tests.fakes.provider import Behaviour, FakeProvider, returning
from tests.layout import Layout

FIXTURES = Path(__file__).parent / "fixtures" / "synthetic_vault"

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


def copy_fixtures(vault: Path) -> None:
    shutil.copytree(FIXTURES, vault, dirs_exist_ok=True)
    vault.chmod(0o700)  # copytree copies the source directory mode


def wire(
    layout: Layout,
    providers: Mapping[str, Provider],
    *,
    store: GrantStore | None = None,
    manifest: Mapping[str, ContentLabel] = MANIFEST,
    clock: Callable[[], float] = time.monotonic,
    policy_clock: Callable[[], datetime] = lambda: NOW,
    capacity: CapacityLimiter | None = None,
) -> Dispatcher:
    copy_fixtures(layout.vault)
    roots = validate_roots(
        code=layout.code,
        vault=layout.vault,
        state=layout.state,
        config=layout.config,
        package_dir=layout.package,
    )
    authorizer = DisclosureAuthorizer(REGISTRY, store or GrantStore(), clock=policy_clock)
    reader = VaultReader(roots, manifest)
    return Dispatcher(authorizer, reader, providers, clock=clock, capacity=capacity)


@dataclass
class World:
    layout: Layout
    store: GrantStore
    provider: FakeProvider
    dispatcher: Dispatcher


def build(
    layout: Layout,
    behaviour: Behaviour | None = None,
    *,
    manifest: Mapping[str, ContentLabel] = MANIFEST,
    clock: Callable[[], float] = time.monotonic,
    policy_clock: Callable[[], datetime] = lambda: NOW,
    capacity: CapacityLimiter | None = None,
) -> World:
    """One fake provider wired to the cloud and local destinations."""
    store = GrantStore()
    provider = FakeProvider(behaviour or returning(ProviderReply("synthetic draft")))
    dispatcher = wire(
        layout,
        {CLOUD.destination_id: provider, LOCAL.destination_id: provider},
        store=store,
        manifest=manifest,
        clock=clock,
        policy_clock=policy_clock,
        capacity=capacity,
    )
    return World(layout, store, provider, dispatcher)


def make_request(**overrides: Any) -> DispatchRequest:
    values: dict[str, Any] = {
        "destination_id": CLOUD.destination_id,
        "purpose": Purpose.EXECUTION,
        "scope": ALL_DOMAINS,
        "instruction": item(Classification.PUBLIC, b"synthetic instruction"),
    }
    return DispatchRequest(**{**values, **overrides})


def send(world: World, **overrides: Any) -> DispatchResult:
    return asyncio.run(world.dispatcher.dispatch(make_request(**overrides)))
