"""A TALOS process that dispatches one synthetic task and exits abruptly at a named point.

Run as ``python -m tests.fakes.crasher <layout base> <point>``. It exits with ``CRASHED``
at the point, without cleanup, as a killed process would. Synthetic data only.
"""

import asyncio
import os
import sys
from pathlib import Path
from typing import Any

from talos.forge.contract import EventSink, ProviderReply, ProviderRequest
from talos.memory.content import ContentStore
from talos.memory.database import Database
from talos.models import Classification
from tests.builders import exact, item
from tests.dispatch_world import build, make_request, new_task
from tests.layout import make_layout

CRASHED = 17
POINTS = (
    "before-begin-commit",
    "after-begin-commit",
    "in-provider",
    "after-draft-file",
    "after-finish-commit",
)
CALLED = "provider-called"
SCHEDULER_POINTS = ("parent-running", "cancel-requested", "child-waiting-approval")


def scheduler_main(base: Path, point: str) -> None:
    """Store a diamond plan, run the scheduler, and exit abruptly at ``point``."""
    from talos.models import Classification as Level
    from tests.memory_world import label
    from tests.scheduler_world import build_scheduler
    from tests.scheduling_world import planned, store_plan

    layout = make_layout(base)
    holder: dict[str, object] = {}

    async def behaviour(request: ProviderRequest, emit: EventSink) -> object:
        (layout.base / CALLED).write_text("called")
        if request.instruction.content.endswith(b"root"):
            if point == "parent-running":
                os._exit(CRASHED)
            if point == "cancel-requested":
                world = holder["world"]
                world.store.request_cancel(holder["root"])  # type: ignore[attr-defined]
                os._exit(CRASHED)
        return ProviderReply("synthetic draft")

    world = build_scheduler(layout, cloud=behaviour)
    holder["world"] = world
    ids = store_plan(
        world.memory,
        planned("root"),
        planned("left", "root", inputs=("root",)),
        planned("right", "root"),
        planned("child", "left", "right", task_label=label(Level.INTERNAL)),
    )
    holder["root"] = ids["root"]
    asyncio.run(world.scheduler.run_until_idle())
    if point == "child-waiting-approval":
        os._exit(CRASHED)


def main(base: Path, point: str) -> None:
    layout = make_layout(base)

    async def behaviour(request: ProviderRequest, emit: EventSink) -> object:
        (layout.base / CALLED).write_text("called")
        if point == "in-provider":
            os._exit(CRASHED)
        return ProviderReply("synthetic draft")

    world = build(layout, behaviour)
    content = item(Classification.CONFIDENTIAL)
    world.store.add(exact(content.digest))
    task_id = new_task()
    # Everything above is committed. Arm the crash for what the dispatcher does next.
    commits = {"count": 0}
    original_commit: Any = vars(Database)["_commit"]
    original_write: Any = vars(ContentStore)["write"]

    def commit(self: Database, connection: Any) -> None:
        commits["count"] += 1
        if point == "before-begin-commit" and commits["count"] == 1:
            os._exit(CRASHED)
        original_commit(self, connection)
        if point == "after-begin-commit" and commits["count"] == 1:
            os._exit(CRASHED)
        if point == "after-finish-commit" and commits["count"] == 2:
            os._exit(CRASHED)

    def write(self: ContentStore, data: bytes) -> str:
        digest: str = original_write(self, data)
        if point == "after-draft-file":
            os._exit(CRASHED)
        return digest

    Database._commit = commit  # type: ignore[method-assign]
    ContentStore.write = write  # type: ignore[method-assign,assignment]
    asyncio.run(world.dispatcher.dispatch(make_request(task_id=task_id, context=(content,))))


if __name__ == "__main__":
    if sys.argv[2] in SCHEDULER_POINTS:
        scheduler_main(Path(sys.argv[1]), sys.argv[2])
    elif sys.argv[2] in POINTS:
        main(Path(sys.argv[1]), sys.argv[2])
    else:
        raise SystemExit("unknown crash point")
