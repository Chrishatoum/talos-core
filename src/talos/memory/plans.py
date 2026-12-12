"""Store a validated plan: the goal, its tasks, dependencies and inputs, in one transaction."""

from talos.atlas.plan import Plan, validate_plan
from talos.council.checks import encode_checks
from talos.council.criteria import encode_criteria
from talos.errors import ConflictError
from talos.memory.database import Database
from talos.memory.records import Goal, Records, Task, new_identifier
from talos.sentinel.registry import PolicyRegistry


class PlanStore:
    def __init__(self, database: Database, records: Records) -> None:
        self._db = database
        self._records = records

    def store(self, plan: Plan, registry: PolicyRegistry) -> dict[str, str]:
        """Validate, then store everything or nothing. Returns each task key's new id."""
        order = validate_plan(plan, registry)
        tasks = {task.key: task for task in plan.tasks}
        ids = {key: new_identifier() for key in order}
        goal = plan.goal
        with self._db.transaction():
            if self._db.query("SELECT 1 FROM goals WHERE goal_id = ?", (goal.goal_id,)):
                raise ConflictError("a goal with this id already exists")
            self._records.create_goal(
                Goal(
                    goal_id=goal.goal_id,
                    owner_id=goal.owner_id,
                    domain=goal.domain,
                    priority=goal.priority,
                    label=goal.label,
                ),
                plan.goal_text,
            )
            self._db.execute(
                "UPDATE goals SET scope = ?, review_default = ? WHERE goal_id = ?",
                (
                    ",".join(sorted(plan.scope)),
                    None if plan.review_default is None else plan.review_default.value,
                    goal.goal_id,
                ),
            )
            for key in order:
                task = tasks[key]
                self._records.create_task(
                    Task(
                        task_id=ids[key],
                        goal_id=goal.goal_id,
                        role=task.role.value,
                        label=task.label,
                        attempt_budget=task.attempt_budget,
                        depends_on=tuple(ids[d] for d in task.depends_on),
                    ),
                    task.requirements,
                    encode_criteria(task.criteria),
                )
                checks = None
                if task.checks is not None:
                    checks = self._records.save_content(encode_checks(task.checks))
                self._db.execute(
                    "UPDATE tasks SET review_level = ?, consequential = ?, checks_digest = ?,"
                    " criteria_count = ? WHERE task_id = ?",
                    (
                        None if task.review_level is None else task.review_level.value,
                        int(task.consequential),
                        checks,
                        len(task.criteria),
                        ids[key],
                    ),
                )
                for position, source in enumerate(task.inputs):
                    self._db.execute(
                        "INSERT INTO task_inputs (task_id, depends_on, position) VALUES (?, ?, ?)",
                        (ids[key], ids[source], position),
                    )
        return ids
