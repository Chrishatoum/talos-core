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
from talos.sentinel.grants import Grants
from talos.sentinel.roots import validate_roots
from talos.vault.gateway import VaultReader
from tests.builders import CLOUD, LOCAL, NOW, REGISTRY, item, label
from tests.fakes.provider import Behaviour, FakeProvider, returning
from tests.layout import Layout
from tests.memory_world import (
    CRITERIA,
    GOAL_TEXT,
    REQUIREMENTS,
    MemoryWorld,
    build_world,
    make_goal,
    make_task,
)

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


_OPEN: dict[Path, MemoryWorld] = {}
_ACTIVE: list[MemoryWorld] = []


def memory_for(layout: Layout) -> MemoryWorld:
    """The one open state database of this layout (a second open would be refused)."""
    existing = _OPEN.get(layout.state)
    if existing is None:
        existing = _OPEN[layout.state] = build_world(layout.state)
    _ACTIVE[:] = [existing]
    return existing


def close_memory() -> None:
    """Close every database opened through this module. Called after each test."""
    for built in _OPEN.values():
        built.database.close()
    _OPEN.clear()
    _ACTIVE.clear()


def new_task(memory: MemoryWorld | None = None) -> str:
    """A fresh synthetic pending task, in its own goal."""
    memory = memory or _ACTIVE[-1]
    goal = make_goal()
    memory.records.create_goal(goal, GOAL_TEXT)
    task = make_task(goal.goal_id)
    memory.records.create_task(task, REQUIREMENTS, CRITERIA)
    return task.task_id


def copy_fixtures(vault: Path) -> None:
    shutil.copytree(FIXTURES, vault, dirs_exist_ok=True)
    vault.chmod(0o700)  # copytree copies the source directory mode


def wire(
    layout: Layout,
    providers: Mapping[str, Provider],
    *,
    store: Grants | None = None,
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
    memory = memory_for(layout)
    authorizer = DisclosureAuthorizer(REGISTRY, store or memory.grants, clock=policy_clock)
    reader = VaultReader(roots, manifest)
    return Dispatcher(authorizer, reader, providers, memory.journal, clock=clock, capacity=capacity)


@dataclass
class World:
    layout: Layout
    store: Grants
    memory: MemoryWorld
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
    memory = memory_for(layout)
    store = memory.grants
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
    return World(layout, store, memory, provider, dispatcher)


def make_request(**overrides: Any) -> DispatchRequest:
    values: dict[str, Any] = {
        "task_id": overrides.get("task_id") or new_task(),
        "destination_id": CLOUD.destination_id,
        "purpose": Purpose.EXECUTION,
        "scope": ALL_DOMAINS,
        "instruction": item(Classification.PUBLIC, b"synthetic instruction"),
    }
    return DispatchRequest(**{**values, **overrides})


def send(world: World, **overrides: Any) -> DispatchResult:
    return asyncio.run(world.dispatcher.dispatch(make_request(**overrides)))
