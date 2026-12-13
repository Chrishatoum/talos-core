"""Shared application service used by local and Telegram interfaces."""

from talos.gate.service import GateService
from talos.gate.workspace import Workspace
from talos.memory.records import Goal, Task, new_identifier
from talos.memory.recovery import Memory
from talos.memory.scheduling import SchedulingStore
from talos.models import Classification, ContentLabel
from talos.sentinel.authorizer import Clock
from talos.sentinel.registry import PolicyRegistry


class ApplicationService:
    def __init__(
        self,
        memory: Memory,
        clock: Clock,
        owner_id: str,
        workspace: Workspace,
        registry: PolicyRegistry | None = None,
    ) -> None:
        self._memory = memory
        self._clock = clock
        self._owner = owner_id
        self._gate = GateService(memory, clock, owner_id, workspace, registry)
        self._scheduling = SchedulingStore(memory.database, memory.content, clock)

    def submit_synthetic_goal(self, text: str) -> tuple[str, str]:
        """Create one PUBLIC synthetic goal/task pair. No provider or scheduler is started."""
        data = text.strip().encode("utf-8")
        if not data or len(data) > 4096:
            raise ValueError("synthetic task text must hold 1 byte to 4 KiB")
        goal_id = new_identifier()
        task_id = new_identifier()
        label = ContentLabel(
            classification=Classification.PUBLIC,
            domains=frozenset({"synthetic"}),
            categories=frozenset({"interface"}),
        )
        goal = Goal(
            goal_id=goal_id,
            owner_id=self._owner,
            domain="synthetic",
            priority=1,
            label=label,
        )
        task = Task(
            task_id=task_id,
            goal_id=goal_id,
            role="writer",
            label=label,
            attempt_budget=1,
        )
        self._memory.records.create_goal(goal, data)
        self._memory.records.create_task(task, data, b'{"criteria":["synthetic task submitted"]}')
        return goal_id, task_id

    def status(self) -> str:
        counts = self._memory.database.query(
            "SELECT state, count(*) FROM tasks GROUP BY state ORDER BY state"
        )
        return "TALOS status: " + (
            ", ".join(f"{state}={count}" for state, count in counts) if counts else "no tasks"
        )

    def tasks(self) -> str:
        rows = self._memory.database.query(
            "SELECT task_id, goal_id, state FROM tasks ORDER BY created_at, task_id"
        )
        if not rows:
            return "Tasks: none"
        return "Tasks: " + ", ".join(f"{task}:{goal}:{state}" for task, goal, state in rows)

    def cancel(self, task_id: str) -> str:
        outcome = self._scheduling.request_cancel(task_id)
        if outcome.cancelling:
            return f"Cancel requested: {task_id}"
        if outcome.cancelled:
            return f"Cancelled: {task_id}"
        raise ValueError("task could not be cancelled")

    def approvals(self) -> str:
        entries = self._gate.inbox()
        if not entries:
            return "Approvals: none"
        return "Approvals: " + ", ".join(f"{entry.kind}:{entry.task_id}" for entry in entries)

    def limits(self) -> str:
        return "Limits: no live provider usage"

    def approve_draft(self, request_id: str, code: str) -> str:
        return self._gate.approve(request_id, code)

    def reject_draft(self, request_id: str, code: str) -> None:
        self._gate.reject(request_id, code)

    def approve_disclosure(self, request_id: str, code: str) -> tuple[str, ...]:
        return self._gate.approve_disclosure(request_id, code)

    def reject_disclosure(self, request_id: str, code: str) -> None:
        self._gate.reject_disclosure(request_id, code)
