"""Goals, tasks and dependencies. Text lives in content files; rows hold ids and digests."""

import secrets
from datetime import UTC, datetime
from enum import StrEnum
from typing import Annotated

from pydantic import Field, StringConstraints

from talos.errors import ConflictError, StateError
from talos.memory.content import ContentStore
from talos.memory.database import Database
from talos.models import Classification, ContentLabel, Name, StrictModel
from talos.sentinel.authorizer import Clock

Identifier = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{32}$")]


class TaskState(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    DRAFT_READY = "draft_ready"
    FAILED = "failed"
    INTERRUPTED = "interrupted"
    CANCELLED = "cancelled"
    ABANDONED = "abandoned"


UNFINISHED = (TaskState.PENDING, TaskState.RUNNING, TaskState.INTERRUPTED)


class Goal(StrictModel):
    goal_id: Identifier
    owner_id: Name
    domain: Name
    priority: Annotated[int, Field(ge=0, le=9)]
    label: ContentLabel


class Task(StrictModel):
    task_id: Identifier
    goal_id: Identifier
    role: Name
    label: ContentLabel
    attempt_budget: Annotated[int, Field(ge=1, le=10)] = 1
    depends_on: tuple[Identifier, ...] = ()


class Unfinished(StrictModel):
    goal_id: Identifier
    task_id: Identifier
    state: TaskState


def new_identifier() -> str:
    return secrets.token_hex(16)


def label_columns(label: ContentLabel) -> tuple[str | None, str, str]:
    """Database form of a label. ``SECRET`` content is never stored."""
    if label.classification is Classification.SECRET:
        raise StateError("secret content is never stored")
    level = None if label.classification is None else label.classification.value
    return level, ",".join(sorted(label.domains)), ",".join(sorted(label.categories))


def label_from(level: object, domains: object, categories: object) -> ContentLabel:
    try:
        return ContentLabel(
            classification=None if level is None else Classification(str(level)),
            domains=frozenset(str(domains).split(",")),
            categories=frozenset(str(categories).split(",")),
        )
    except ValueError:
        raise StateError("a stored label is invalid") from None


def timestamp(clock: Clock) -> str:
    now = clock()
    if now.tzinfo is None or now.utcoffset() is None:
        raise StateError("the clock must be timezone-aware")
    return now.astimezone(UTC).isoformat()


def parse_time(value: object) -> datetime:
    try:
        parsed = datetime.fromisoformat(str(value))
    except ValueError:
        raise StateError("a stored time is invalid") from None
    if parsed.tzinfo is None:
        raise StateError("a stored time is invalid")
    return parsed


class Records:
    def __init__(self, database: Database, content: ContentStore, clock: Clock) -> None:
        self._db = database
        self._content = content
        self._clock = clock

    def save_content(self, data: bytes) -> str:
        """Write content and record it. Call inside a transaction."""
        return self._save_content(data)

    def _save_content(self, data: bytes) -> str:
        digest = self._content.write(data)
        self._db.execute(
            "INSERT INTO content (digest, size) VALUES (?, ?)"
            " ON CONFLICT (digest) DO UPDATE SET removed_at = NULL",
            (digest, len(data)),
        )
        return digest

    def create_goal(self, goal: Goal, text: bytes) -> None:
        columns = label_columns(goal.label)
        with self._db.transaction():
            digest = self._save_content(text)
            existing = self._db.query(
                "SELECT owner_id, domain, priority, classification, domains, categories,"
                " text_digest FROM goals WHERE goal_id = ?",
                (goal.goal_id,),
            )
            wanted = (goal.owner_id, goal.domain, goal.priority, *columns, digest)
            if existing:
                if existing[0] != wanted:
                    raise ConflictError("a goal with this id already exists")
                return
            self._db.execute(
                "INSERT INTO goals (goal_id, owner_id, domain, priority, classification,"
                " domains, categories, text_digest, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    goal.goal_id,
                    goal.owner_id,
                    goal.domain,
                    goal.priority,
                    *columns,
                    digest,
                    timestamp(self._clock),
                ),
            )

    def create_task(self, task: Task, requirements: bytes, criteria: bytes) -> None:
        columns = label_columns(task.label)
        with self._db.transaction():
            if not self._db.query("SELECT 1 FROM goals WHERE goal_id = ?", (task.goal_id,)):
                raise StateError("the goal does not exist")
            required = self._save_content(requirements)
            wanted_criteria = self._save_content(criteria)
            existing = self._db.query(
                "SELECT goal_id, role, classification, domains, categories, requirements_digest,"
                " criteria_digest, attempt_budget FROM tasks WHERE task_id = ?",
                (task.task_id,),
            )
            wanted = (
                task.goal_id,
                task.role,
                *columns,
                required,
                wanted_criteria,
                task.attempt_budget,
            )
            if existing:
                stored = {
                    str(r[0])
                    for r in self._db.query(
                        "SELECT depends_on FROM dependencies WHERE task_id = ?", (task.task_id,)
                    )
                }
                if existing[0] != wanted or stored != set(task.depends_on):
                    raise ConflictError("a task with this id already exists")
                return
            for dependency in task.depends_on:
                found = self._db.query(
                    "SELECT 1 FROM tasks WHERE task_id = ? AND goal_id = ?",
                    (dependency, task.goal_id),
                )
                if not found:
                    raise ConflictError("a dependency must be an existing task of the same goal")
            self._db.execute(
                "INSERT INTO tasks (task_id, goal_id, role, classification, domains, categories,"
                " requirements_digest, criteria_digest, state, attempt_budget, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?)",
                (
                    task.task_id,
                    task.goal_id,
                    task.role,
                    *columns,
                    required,
                    wanted_criteria,
                    task.attempt_budget,
                    timestamp(self._clock),
                ),
            )
            for dependency in sorted(set(task.depends_on)):
                self._db.execute(
                    "INSERT INTO dependencies (task_id, depends_on) VALUES (?, ?)",
                    (task.task_id, dependency),
                )

    def cancel_task(self, task_id: str) -> None:
        with self._db.transaction():
            state = self.task_state(task_id)
            if state is not TaskState.PENDING:
                raise ConflictError("only a pending task can be cancelled")
            self._db.execute(
                "UPDATE tasks SET state = 'cancelled', ended_at = ? WHERE task_id = ?",
                (timestamp(self._clock), task_id),
            )

    def task_state(self, task_id: str) -> TaskState:
        rows = self._db.query("SELECT state FROM tasks WHERE task_id = ?", (task_id,))
        if not rows:
            raise StateError("the task does not exist")
        try:
            return TaskState(str(rows[0][0]))
        except ValueError:
            raise StateError("a stored task state is invalid") from None

    def get_goal(self, goal_id: str) -> Goal:
        rows = self._db.query(
            "SELECT owner_id, domain, priority, classification, domains, categories"
            " FROM goals WHERE goal_id = ?",
            (goal_id,),
        )
        if not rows:
            raise StateError("the goal does not exist")
        owner, domain, priority, level, domains, categories = rows[0]
        try:
            return Goal(
                goal_id=goal_id,
                owner_id=str(owner),
                domain=str(domain),
                priority=int(str(priority)),
                label=label_from(level, domains, categories),
            )
        except ValueError:
            raise StateError("a stored goal is invalid") from None

    def get_task(self, task_id: str) -> Task:
        rows = self._db.query(
            "SELECT goal_id, role, classification, domains, categories, attempt_budget"
            " FROM tasks WHERE task_id = ?",
            (task_id,),
        )
        if not rows:
            raise StateError("the task does not exist")
        goal_id, role, level, domains, categories, budget = rows[0]
        dependencies = self._db.query(
            "SELECT depends_on FROM dependencies WHERE task_id = ? ORDER BY depends_on",
            (task_id,),
        )
        try:
            return Task(
                task_id=task_id,
                goal_id=str(goal_id),
                role=str(role),
                label=label_from(level, domains, categories),
                attempt_budget=int(str(budget)),
                depends_on=tuple(str(r[0]) for r in dependencies),
            )
        except ValueError:
            raise StateError("a stored task is invalid") from None

    def goal_text(self, goal_id: str) -> bytes:
        rows = self._db.query("SELECT text_digest FROM goals WHERE goal_id = ?", (goal_id,))
        if not rows:
            raise StateError("the goal does not exist")
        return self._content.read(str(rows[0][0]))

    def task_texts(self, task_id: str) -> tuple[bytes, bytes]:
        rows = self._db.query(
            "SELECT requirements_digest, criteria_digest FROM tasks WHERE task_id = ?", (task_id,)
        )
        if not rows:
            raise StateError("the task does not exist")
        return self._content.read(str(rows[0][0])), self._content.read(str(rows[0][1]))

    def unfinished(self) -> tuple[Unfinished, ...]:
        rows = self._db.query(
            "SELECT goal_id, task_id, state FROM tasks"
            " WHERE state IN ('pending', 'running', 'interrupted') ORDER BY created_at, task_id"
        )
        try:
            return tuple(
                Unfinished(goal_id=str(g), task_id=str(t), state=TaskState(str(s)))
                for g, t, s in rows
            )
        except ValueError:
            raise StateError("a stored task is invalid") from None
