"""Offline dashboard preview: replay synthetic scheduler runs as one self-contained HTML file.

Run with ``uv run python -m tests.tools.dashboard_preview [output.html]``.

Everything here is synthetic: trusted plans, fake workers and a temporary state root that is
deleted afterwards. The real state root, the vault and any configuration are never opened.
The page shows ids, keys, roles, states, destinations, reasons and times only, never task text
or drafts. It loads nothing from the network. Not part of the application: nothing in
``src/talos`` imports it.
"""

import asyncio
import html
import json
import sys
import tempfile
from collections.abc import Awaitable, Callable, Coroutine
from pathlib import Path
from typing import Any

from talos.council.levels import ReviewLevel
from talos.forge.capacity import CapacityLimiter
from talos.forge.contract import (
    EventSink,
    ProviderFailure,
    ProviderReply,
    ProviderRequest,
    ProviderStatus,
)
from talos.models import Classification, Purpose
from talos.nexus.router import RoutingTable
from talos.nexus.scheduler import Wake
from talos.nexus.status import task_status
from tests.builders import CLOUD, CLOUD_2, LOCAL, standing
from tests.dispatch_world import close_memory
from tests.layout import make_layout
from tests.memory_world import label
from tests.scheduler_world import ALL_ROLES, REVIEW_TABLE, SchedulerWorld, build_scheduler
from tests.scheduling_world import planned, store_plan

DESTINATIONS = (CLOUD.destination_id, LOCAL.destination_id)
Frame = dict[str, Any]


class Recorder:
    """Takes a snapshot of the scheduler's recorded state after every step."""

    def __init__(
        self,
        world: SchedulerWorld,
        plan: dict[str, str],
        plan_shape: list[Any],
        destinations: tuple[str, ...] = DESTINATIONS,
    ) -> None:
        self.world = world
        self.destinations = destinations
        self.keys = {task_id: key for key, task_id in plan.items()}
        self.shape = plan_shape
        self.frames: list[Frame] = []
        scheduler = world.scheduler
        cycle, done = scheduler._cycle, scheduler._done

        def recorded_cycle(causes: set[Wake]) -> None:
            before = scheduler.in_flight()
            cycle(causes)
            started = sorted(self.keys[t] for t in scheduler.in_flight() - before if t in self.keys)
            woke = ", ".join(sorted(c.value.replace("_", " ") for c in causes))
            text = f"Wake-up ({woke})"
            if started:
                text += ": started " + ", ".join(started)
            self.snap(text)

        def recorded_done(task_id: str, destination_id: str, task: "asyncio.Task[None]") -> None:
            done(task_id, destination_id, task)
            if task_id in self.keys:
                status = self.status(task_id)
                self.snap(f"Attempt ended: {self.keys[task_id]} on {destination_id} → {status}")

        scheduler._cycle = recorded_cycle  # type: ignore[method-assign]
        scheduler._done = recorded_done  # type: ignore[method-assign]

    def status(self, task_id: str) -> str:
        store = self.world.store
        return task_status(
            store.facts(task_id), self.world.capacity.is_held, store.last_destination(task_id)
        )

    def snap(self, event: str) -> None:
        store, capacity = self.world.store, self.world.capacity
        database = self.world.memory.database
        tasks = []
        for key, deps, inputs in self.shape:
            task_id = next(t for t, k in self.keys.items() if k == key)
            facts = store.facts(task_id)
            route = database.query(
                "SELECT destination_id, reason FROM route_decisions WHERE task_id = ?"
                " ORDER BY sequence DESC LIMIT 1",
                (task_id,),
            )
            tasks.append(
                {
                    "key": key,
                    "id": task_id[:8],
                    "role": facts.role,
                    "state": facts.state.value,
                    "status": self.status(task_id),
                    "deps": deps,
                    "inputs": inputs,
                    "route": [route[0][0], route[0][1]] if route else None,
                    "attempts": store.last_destination(task_id),
                }
            )
        pauses = store.destination_states()
        workers = []
        for destination in self.destinations:
            pause = pauses.get(destination)
            workers.append(
                {
                    "destination": destination,
                    "in_use": capacity._live[destination],
                    "limit": capacity._per_destination,
                    "held": capacity.is_held(destination),
                    "pause": None
                    if pause is None
                    else {
                        "state": pause.state,
                        "reason": pause.reason,
                        "until": None if pause.until is None else pause.until.strftime("%H:%M"),
                    },
                }
            )
        self.frames.append(
            {
                "time": self.world.memory.clock().strftime("%H:%M:%S"),
                "event": event,
                "tasks": tasks,
                "workers": workers,
            }
        )


Scenario = Callable[[Path], Coroutine[Any, Any, list[Frame]]]


def shape(*tasks: tuple[str, list[str], list[str]]) -> list[Any]:
    return [list(t) for t in tasks]


def key_of(request: ProviderRequest) -> str:
    """The synthetic task key, the last word of its synthetic instruction."""
    return request.instruction.content.decode().rsplit(" ", 1)[-1]


def replying(
    holder: dict[str, Recorder], delay: float = 0.01
) -> Callable[[ProviderRequest, EventSink], Awaitable[object]]:
    async def behaviour(request: ProviderRequest, emit: EventSink) -> object:
        holder["recorder"].snap(f"Worker running: {key_of(request)}")
        await asyncio.sleep(delay)
        return ProviderReply("synthetic draft")

    return behaviour


async def parallel_branches(base: Path) -> list[Frame]:
    holder: dict[str, Recorder] = {}
    world = build_scheduler(
        make_layout(base), cloud=replying(holder), capacity=CapacityLimiter(per_destination=2)
    )
    plan = store_plan(
        world.memory,
        planned("left"),
        planned("right"),
        planned("join", "left", "right", inputs=("left", "right")),
    )
    recorder = Recorder(
        world,
        plan,
        shape(("left", [], []), ("right", [], []), ("join", ["left", "right"], ["left", "right"])),
    )
    holder["recorder"] = recorder
    recorder.snap("Plan stored: two independent branches and a task that joins them")
    await world.scheduler.run_until_idle()
    return recorder.frames


async def grant_arrives(base: Path) -> list[Frame]:
    holder: dict[str, Recorder] = {}
    world = build_scheduler(make_layout(base), cloud=replying(holder))
    plan = store_plan(
        world.memory,
        planned("collect"),
        planned(
            "summarise", "collect", inputs=("collect",), task_label=label(Classification.INTERNAL)
        ),
    )
    recorder = Recorder(
        world, plan, shape(("collect", [], []), ("summarise", ["collect"], ["collect"]))
    )
    holder["recorder"] = recorder
    recorder.snap(
        "Plan stored: the second task is internal and needs a standing grant for the cloud"
    )
    await world.scheduler.run_until_idle()
    world.memory.clock.advance(minutes=3)
    world.memory.grants.add(standing())
    recorder.snap("Owner adds a standing grant for fake-cloud")
    world.scheduler.wake(Wake.GRANTS)
    await world.scheduler.run_until_idle()
    return recorder.frames


async def capacity(base: Path) -> list[Frame]:
    holder: dict[str, Recorder] = {}
    world = build_scheduler(make_layout(base), cloud=replying(holder, 0.02))
    plan = store_plan(world.memory, planned("first"), planned("second"), planned("third"))
    recorder = Recorder(
        world, plan, shape(("first", [], []), ("second", [], []), ("third", [], []))
    )
    holder["recorder"] = recorder
    recorder.snap("Plan stored: three independent tasks, one slot on fake-cloud")
    await world.scheduler.run_until_idle()
    return recorder.frames


async def unavailable_worker(base: Path) -> list[Frame]:
    async def flaky(request: ProviderRequest, emit: EventSink) -> object:
        if request.instruction.content.endswith(b"flaky"):
            raise ProviderFailure(ProviderStatus.UNAVAILABLE)
        return ProviderReply("synthetic draft")

    table = RoutingTable(capabilities={CLOUD.destination_id: ALL_ROLES}, preference=())
    world = build_scheduler(make_layout(base), cloud=flaky, table=table)
    plan = store_plan(world.memory, planned("flaky"))
    recorder = Recorder(world, plan, shape(("flaky", [], [])))
    recorder.snap("Plan stored: fake-cloud will report itself unavailable")
    await world.scheduler.run_until_idle()
    later = store_plan(world.memory, planned("next"))
    recorder.keys.update({task_id: key for key, task_id in later.items()})
    recorder.shape.append(["next", [], []])
    recorder.snap("A second task arrives while fake-cloud cools down")
    world.scheduler.wake(Wake.OWNER)
    await world.scheduler.run_until_idle()
    world.memory.clock.advance(minutes=5)
    world.scheduler.wake(Wake.TIMER)
    recorder.snap("Five minutes later the cooldown timer fires (the failed task is not retried)")
    await world.scheduler.run_until_idle()
    return recorder.frames


async def cancellation(base: Path) -> list[Frame]:
    started = asyncio.Event()
    holder: dict[str, SchedulerWorld] = {}

    async def hangs(request: ProviderRequest, emit: EventSink) -> object:
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            # What the subprocess worker does when it cannot confirm cleanup.
            holder["world"].capacity.hold(CLOUD.destination_id, "f" * 32)
            raise
        return None

    world = build_scheduler(make_layout(base), cloud=hangs)
    holder["world"] = world
    plan = store_plan(
        world.memory, planned("draft"), planned("review", "draft"), planned("send", "review")
    )
    recorder = Recorder(
        world, plan, shape(("draft", [], []), ("review", ["draft"], []), ("send", ["review"], []))
    )
    recorder.snap("Plan stored: a chain of three tasks; the worker for the first one hangs")
    runner = asyncio.create_task(world.scheduler.run_until_idle())
    await started.wait()
    world.memory.clock.advance(minutes=2)
    recorder.snap("The first task is running")
    world.scheduler.cancel_task(plan["draft"])
    recorder.snap("Owner cancels the first task: it shows Cancelling until its worker returns")
    await runner
    recorder.snap("Settled: the worker's cleanup was not confirmed, so fake-cloud stays held")
    return recorder.frames


def verdict(result: str) -> str:
    return json.dumps(
        {
            "verdict": result,
            "criteria": [{"id": "c1", "result": result}],
            "corrections": "" if result == "pass" else "synthetic correction",
        }
    )


async def independent_review(base: Path) -> list[Frame]:
    holder: dict[str, Recorder] = {}
    failed: set[str] = set()

    async def worker(request: ProviderRequest, emit: EventSink) -> object:
        recorder = holder["recorder"]
        if request.purpose is not Purpose.REVIEW:
            recorder.snap(f"Worker writing: {key_of(request)}")
            await asyncio.sleep(0.01)
            return ProviderReply("synthetic draft")
        writer = next(
            key
            for key in ("passes", "revised")
            if any(item.content.endswith(key.encode()) for item in request.context)
        )
        recorder.snap(f"Reviewer checking: {writer}")
        await asyncio.sleep(0.01)
        if writer == "revised" and writer not in failed:
            failed.add(writer)
            return ProviderReply(verdict("fail"))
        return ProviderReply(verdict("pass"))

    world = build_scheduler(
        make_layout(base), cloud=worker, cloud_2=worker, local=worker, table=REVIEW_TABLE
    )
    independent = ReviewLevel.INDEPENDENT
    plan = store_plan(
        world.memory,
        planned("passes", level=independent),
        planned("revised", level=independent),
        planned("unreviewed", level=independent, task_label=label(Classification.RESTRICTED)),
    )
    recorder = Recorder(
        world,
        plan,
        shape(("passes", [], []), ("revised", [], []), ("unreviewed", [], [])),
        (CLOUD.destination_id, CLOUD_2.destination_id, LOCAL.destination_id),
    )
    holder["recorder"] = recorder
    recorder.snap(
        "Plan stored: three reviewed drafts; the restricted one may only be reviewed"
        " locally, by a vendor other than its writer's"
    )
    await world.scheduler.run_until_idle()
    recorder.snap("Settled: one verified, one verified after a revision, one awaiting a reviewer")
    return recorder.frames


SCENARIOS: list[tuple[str, Scenario]] = [
    ("Parallel branches", parallel_branches),
    ("A grant arrives", grant_arrives),
    ("Waiting for capacity", capacity),
    ("An unavailable worker", unavailable_worker),
    ("Cancellation", cancellation),
    ("Independent review", independent_review),
]


def build_preview() -> list[dict[str, Any]]:
    runs = []
    for title, scenario in SCENARIOS:
        with tempfile.TemporaryDirectory() as directory:
            try:
                frames = asyncio.run(scenario(Path(directory).resolve()))
            finally:
                close_memory()
        runs.append({"title": title, "frames": frames})
    return runs


def write_preview(path: Path) -> Path:
    data = json.dumps(build_preview()).replace("</", "<\\/")
    page = TEMPLATE.replace("__RUNS__", data).replace("__TITLE__", html.escape("TALOS preview"))
    path.write_text(page, encoding="utf-8")
    return path


TEMPLATE = (Path(__file__).parent / "preview_template.html").read_text(encoding="utf-8")


if __name__ == "__main__":
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("talos-preview.html")
    print(f"wrote {write_preview(target).resolve()}")
