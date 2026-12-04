"""A temporary state database with synthetic goals and tasks. Nothing here is real data."""

import secrets
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from talos.memory.content import ContentStore
from talos.memory.database import Database
from talos.memory.grants import SqliteGrantStore
from talos.memory.journal import SqliteJournal
from talos.memory.records import Goal, Records, Task
from talos.models import Classification, ContentLabel
from talos.sentinel.grants import Grants

START = datetime(2026, 12, 4, 10, 0, tzinfo=UTC)
GOAL_TEXT = b"synthetic goal text"
REQUIREMENTS = b"synthetic requirements"
CRITERIA = b"synthetic criteria"


class FakeClock:
    """A settable UTC clock."""

    def __init__(self, now: datetime = START) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **delta: float) -> None:
        self.now += timedelta(**delta)


def label(
    classification: Classification | None = Classification.INTERNAL,
    domains: tuple[str, ...] = ("university",),
    categories: tuple[str, ...] = ("deadlines",),
) -> ContentLabel:
    return ContentLabel(
        classification=classification,
        domains=frozenset(domains),
        categories=frozenset(categories),
    )


def new_id() -> str:
    return secrets.token_hex(16)


def make_goal(**overrides: object) -> Goal:
    values: dict[str, object] = {
        "goal_id": new_id(),
        "owner_id": "owner",
        "domain": "university",
        "priority": 1,
        "label": label(),
    }
    return Goal(**{**values, **overrides})  # type: ignore[arg-type]


def make_task(goal_id: str, **overrides: object) -> Task:
    values: dict[str, object] = {
        "task_id": new_id(),
        "goal_id": goal_id,
        "role": "writer",
        "label": label(),
    }
    return Task(**{**values, **overrides})  # type: ignore[arg-type]


@dataclass
class MemoryWorld:
    state: Path
    database: Database
    content: ContentStore
    records: Records
    grants: SqliteGrantStore
    journal: SqliteJournal
    clock: FakeClock

    def goal_with_task(self, **task_overrides: object) -> tuple[Goal, Task]:
        goal = make_goal()
        self.records.create_goal(goal, GOAL_TEXT)
        task = make_task(goal.goal_id, **task_overrides)
        self.records.create_task(task, REQUIREMENTS, CRITERIA)
        return goal, task


def build_world(state: Path, clock: FakeClock | None = None) -> MemoryWorld:
    clock = clock or FakeClock()
    state.mkdir(mode=0o700, exist_ok=True)
    database = Database.open(state)
    content = ContentStore(state / "memory" / "content")
    return MemoryWorld(
        state,
        database,
        content,
        Records(database, content, clock),
        SqliteGrantStore(database, clock),
        SqliteJournal(database, content, clock),
        clock,
    )


@contextmanager
def memory_world(state: Path, clock: FakeClock | None = None) -> Iterator[MemoryWorld]:
    world = build_world(state, clock)
    try:
        yield world
    finally:
        world.database.close()


StoreFactory = Callable[[], Grants]
