"""Owner commands for tasks, goals and destinations. They need TALOS stopped."""

from collections.abc import Iterator

import pytest

from talos.__main__ import main
from talos.forge.contract import ProviderStatus
from talos.forge.ledger import RunLedger
from talos.memory.recovery import Memory, open_memory
from talos.memory.scheduling import SchedulingStore, WaitReason
from tests.layout import Layout
from tests.memory_world import FakeClock, MemoryWorld
from tests.scheduling_world import finish_with_draft, goal_of, planned, start_attempt, store_plan

MARKER = "synthetic-command-marker-58"


def command(layout: Layout, *arguments: str) -> int:
    config = str(layout.write_config())
    return main([*arguments, "--config", config], env={}, package_dir=layout.package)


@pytest.fixture
def memory(layout: Layout) -> Iterator[Memory]:
    layout.write_config()
    opened = open_memory(layout.state)
    yield opened
    opened.close()


def world_of(layout: Layout, memory: Memory) -> MemoryWorld:
    return MemoryWorld(
        layout.state,
        memory.database,
        memory.content,
        memory.records,
        memory.grants,
        memory.journal,
        FakeClock(),
    )


def states(memory: Memory) -> dict[str, str]:
    return {str(t): str(s) for t, s in memory.database.query("SELECT task_id, state FROM tasks")}


def test_retry_and_abandon_commands(
    layout: Layout, memory: Memory, capsys: pytest.CaptureFixture[str]
) -> None:
    world = world_of(layout, memory)
    ids = store_plan(world, planned("a"), planned("b"), planned("c", "b"))
    finish_with_draft(world, ids["a"], status=ProviderStatus.UNAVAILABLE)
    world.journal.interrupt(start_attempt(world, ids["b"]))
    memory.close()
    assert command(layout, "task", "retry", ids["a"]) == 0
    assert command(layout, "task", "abandon", ids["b"]) == 0
    out = capsys.readouterr().out
    assert f"retried {ids['a']}" in out
    assert f"abandoned {ids['b']}" in out and f"cancelled {ids['c']}" in out
    reopened = open_memory(layout.state)
    try:
        assert states(reopened) == {
            ids["a"]: "pending",
            ids["b"]: "abandoned",
            ids["c"]: "cancelled",
        }
    finally:
        reopened.close()
    assert command(layout, "task", "retry", ids["b"]) == 1
    assert "only a failed or interrupted task" in capsys.readouterr().err


def test_cancel_commands_cascade(
    layout: Layout, memory: Memory, capsys: pytest.CaptureFixture[str]
) -> None:
    world = world_of(layout, memory)
    first = store_plan(world, planned("a"), planned("b", "a"))
    second = store_plan(world, planned("x"), planned("y"))
    goal = goal_of(world, second["x"])
    memory.close()
    assert command(layout, "task", "cancel", first["a"]) == 0
    assert command(layout, "goal", "cancel", goal) == 0
    reopened = open_memory(layout.state)
    try:
        assert set(states(reopened).values()) == {"cancelled"}
    finally:
        reopened.close()


def test_goal_show_lists_reasons_and_destination_held(
    layout: Layout, memory: Memory, capsys: pytest.CaptureFixture[str]
) -> None:
    world = world_of(layout, memory)
    ids = store_plan(world, planned("a"), planned("b", "a"), planned("c"))
    start_attempt(world, ids["a"])
    SchedulingStore(memory.database, memory.content, FakeClock()).request_cancel(ids["a"])
    store = SchedulingStore(memory.database, memory.content, FakeClock())
    store.set_waiting(ids["c"], WaitReason.CAPACITY, "fake-cloud")
    goal = goal_of(world, ids["a"])
    memory.close()
    ledger = RunLedger.open(layout.state)
    ledger.create("fake-local")  # an unconfirmed run on the attempt's destination
    ledger.close()
    assert command(layout, "goal", "show", goal) == 0
    out = capsys.readouterr().out
    assert f"{ids['a']}  writer  Cancelled · destination held" in out
    assert f"{ids['b']}  writer  Cancelled" in out
    assert f"{ids['c']}  writer  Pending: capacity (fake-cloud)" in out


def test_destination_clear(
    layout: Layout, memory: Memory, capsys: pytest.CaptureFixture[str]
) -> None:
    SchedulingStore(memory.database, memory.content, FakeClock()).pause("fake-cloud", "auth_error")
    memory.close()
    assert command(layout, "destination", "clear", "fake-cloud") == 0
    assert "cleared fake-cloud" in capsys.readouterr().out
    reopened = open_memory(layout.state)
    try:
        assert reopened.database.query("SELECT count(*) FROM destination_states") == [(0,)]
        assert reopened.database.query(
            "SELECT cleared_by, paused_reason FROM destination_clearances"
        ) == [("owner", "auth_error")]
    finally:
        reopened.close()


@pytest.mark.parametrize(
    "arguments",
    [
        ("task", "retry", "a" * 32),
        ("task", "abandon", "a" * 32),
        ("task", "cancel", "a" * 32),
        ("goal", "cancel", "a" * 32),
        ("goal", "show", "a" * 32),
        ("destination", "clear", "fake-cloud"),
    ],
)
def test_commands_refuse_while_state_is_held(
    layout: Layout, memory: Memory, arguments: tuple[str, ...], capsys: pytest.CaptureFixture[str]
) -> None:
    assert command(layout, *arguments) == 1
    assert "another TALOS process" in capsys.readouterr().err


def test_output_has_no_content(
    layout: Layout, memory: Memory, capsys: pytest.CaptureFixture[str]
) -> None:
    world = world_of(layout, memory)
    from talos.atlas.plan import Plan, PlannedGoal
    from talos.memory.plans import PlanStore
    from tests.builders import REGISTRY, label
    from tests.memory_world import new_id

    task = planned("a").model_copy(update={"requirements": MARKER.encode()})
    plan = Plan(
        goal=PlannedGoal(
            goal_id=new_id(), owner_id="owner", domain="university", priority=1, label=label()
        ),
        goal_text=MARKER.encode(),
        scope=frozenset({"university"}),
        tasks=(task,),
    )
    ids = PlanStore(world.database, world.records).store(plan, REGISTRY)
    goal = goal_of(world, ids["a"])
    memory.close()
    command(layout, "goal", "show", goal)
    command(layout, "task", "cancel", ids["a"])
    captured = capsys.readouterr()
    assert MARKER not in captured.out + captured.err


def test_retry_command_starts_an_owner_revision_after_review_failed(
    layout: Layout, memory: Memory, capsys: pytest.CaptureFixture[str]
) -> None:
    from talos.council.checks import StructureChecks
    from talos.council.levels import ReviewLevel
    from talos.memory.verification import VerificationStore
    from talos.nexus.review import ReviewStep

    world = world_of(layout, memory)
    ids = store_plan(
        world,
        planned(
            "a",
            level=ReviewLevel.CHECKS,
            checks=StructureChecks(headings=("# " + MARKER,)),
        ),
    )
    for _ in range(3):  # two automatic rounds, then review failed
        finish_with_draft(world, ids["a"], MARKER.encode())
        ReviewStep(
            VerificationStore(memory.database, memory.content, world.clock),
            SchedulingStore(memory.database, memory.content, world.clock),
        ).advance()
    memory.close()
    assert command(layout, "task", "retry", ids["a"]) == 0
    out = capsys.readouterr().out
    assert out == f"retried {ids['a']}\n"
    assert MARKER not in out
    reopened = open_memory(layout.state)
    try:
        assert reopened.database.query(
            "SELECT started_by FROM revisions ORDER BY started_at, round"
        ) == [("automatic",), ("automatic",), ("owner",)]
    finally:
        reopened.close()
