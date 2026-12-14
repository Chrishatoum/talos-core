"""The Telegram-independent application service (design: Application service)."""

from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import pytest

from talos.config import SubmissionConfig
from talos.errors import ConflictError, SubmissionError
from talos.forge.capacity import CapacityLimiter
from talos.memory.approvals import ApprovalStore
from talos.memory.messaging import MessagingStore
from talos.memory.recovery import Memory
from talos.nexus.quota import Allowance, QuotaReport
from talos.service import ApplicationService
from tests.builders import REGISTRY
from tests.memory_world import MemoryWorld, memory_world
from tests.unit.test_gate_service import OWNER, awaiting, failed

SUBMISSION = SubmissionConfig.model_validate(
    {
        "classification": "internal",
        "domain": "university",
        "category": "deadlines",
        "criteria": ("Covers every listed exam",),
    }
)


class Control:
    """Records what the service asks of the scheduler after its transaction commits."""

    def __init__(self) -> None:
        self.woken = 0
        self.stopped: list[str] = []

    def wake_owner(self) -> None:
        self.woken += 1

    def stop_workers(self, task_ids: tuple[str, ...]) -> None:
        self.stopped.extend(task_ids)


@pytest.fixture
def world(tmp_path: Path) -> Iterator[MemoryWorld]:
    with memory_world(tmp_path / "state") as built:
        yield built


def service(
    world: MemoryWorld,
    control: Control | None = None,
    quotas: dict[str, QuotaReport] | None = None,
    capacity: CapacityLimiter | None = None,
) -> ApplicationService:
    memory = Memory(world.database, world.content, world.records, world.grants, world.journal)
    return ApplicationService(
        memory,
        world.clock,
        OWNER,
        REGISTRY,
        submission=SUBMISSION,
        control=control,
        capacity=capacity,
        quotas=lambda: dict(quotas or {}),
    )


def test_submit_creates_goal_and_task_in_the_callers_transaction(world: MemoryWorld) -> None:
    control = Control()
    app = service(world, control)
    with pytest.raises(RuntimeError), world.database.transaction():
        app.submit("synthetic revision plan")
        raise RuntimeError
    app.discard_after_commit()  # what an interface does when its transaction rolls back
    app.run_after_commit()
    assert world.database.query("SELECT count(*) FROM goals") == [(0,)]
    assert control.woken == 0
    submitted = app.submit("synthetic revision plan")
    app.run_after_commit()
    assert control.woken == 1
    assert submitted.classification == "internal"
    assert submitted.level == "independent_and_owner"
    owner = world.database.query(
        "SELECT g.owner_id, t.classification FROM tasks t JOIN goals g USING (goal_id)"
    )
    assert owner == [(OWNER, "internal")]


def test_submit_refuses_restricted_without_storing(world: MemoryWorld) -> None:
    with pytest.raises(SubmissionError):
        service(world).submit("restricted: synthetic")
    assert world.database.query("SELECT count(*) FROM goals") == [(0,)]


def test_submit_without_a_configured_label_is_refused(world: MemoryWorld) -> None:
    memory = Memory(world.database, world.content, world.records, world.grants, world.journal)
    app = ApplicationService(memory, world.clock, OWNER, REGISTRY, submission=None)
    with pytest.raises(SubmissionError, match=r"telegram\.submission"):
        app.submit("synthetic")


def test_pause_stops_new_launches_and_survives_restart(world: MemoryWorld) -> None:
    app = service(world)
    assert app.pause("telegram") is True
    assert MessagingStore(world.database, world.clock).paused()
    assert service(world).overview().paused is True
    assert app.resume() is False
    assert not MessagingStore(world.database, world.clock).paused()


def test_limits_shows_unknown_without_a_trusted_report(world: MemoryWorld) -> None:
    limits = service(world).limits()
    assert {entry.destination_id for entry in limits} == {
        d.destination_id for d in REGISTRY.destinations if d.kind.value != "telegram"
    }
    assert all(entry.report is None for entry in limits)


def test_limits_shows_a_trusted_report_with_its_age(world: MemoryWorld) -> None:
    now = world.clock()
    report = QuotaReport(
        remaining=Allowance(session=40, weekly=70),
        observed=now - timedelta(minutes=3),
        session_reset=now + timedelta(hours=2),
        weekly_reset=now + timedelta(days=3),
    )
    (entry,) = [e for e in service(world, quotas={"fake-cloud": report}).limits() if e.report]
    assert entry.destination_id == "fake-cloud"
    assert entry.report == report
    assert entry.age == timedelta(minutes=3)


def _presented(world: MemoryWorld, task: str) -> tuple[str, str]:
    request = ApprovalStore(world.database, world.content, world.clock).present(task)
    return request.request_id, request.code


def test_approve_presented_needs_a_completed_local_presentation(world: MemoryWorld) -> None:
    task = awaiting(world)
    request_id, code = _presented(world, task)
    app = service(world)
    with pytest.raises(ConflictError, match="presented locally"):
        app.approve_presented(request_id, code)
    ApprovalStore(world.database, world.content, world.clock).confirm_presented(request_id)
    control = Control()
    app = service(world, control)
    status = app.approve_presented(request_id, code)
    app.run_after_commit()
    assert "approved" in status.lower() or "accepted" in status.lower()
    assert world.database.query("SELECT acceptance FROM tasks WHERE task_id = ?", (task,)) == [
        ("accepted",)
    ]
    assert control.woken == 1
    with pytest.raises(ConflictError):
        app.approve_presented(request_id, code)  # replayed


def test_expired_presentation_is_refused(world: MemoryWorld) -> None:
    task = awaiting(world)
    request_id, code = _presented(world, task)
    ApprovalStore(world.database, world.content, world.clock).confirm_presented(request_id)
    world.clock.advance(hours=25)
    with pytest.raises(ConflictError, match="expired"):
        service(world).approve_presented(request_id, code)


def test_confirming_an_expired_or_closed_request_fails(world: MemoryWorld) -> None:
    task = awaiting(world)
    request_id, _ = _presented(world, task)
    world.clock.advance(hours=25)
    with pytest.raises(ConflictError):
        ApprovalStore(world.database, world.content, world.clock).confirm_presented(request_id)


def test_reject_presented_also_needs_the_presentation(world: MemoryWorld) -> None:
    task = awaiting(world)
    request_id, code = _presented(world, task)
    with pytest.raises(ConflictError, match="presented locally"):
        service(world).reject_presented(request_id, code)
    ApprovalStore(world.database, world.content, world.clock).confirm_presented(request_id)
    service(world).reject_presented(request_id, code)
    assert world.database.query("SELECT state FROM review_requests") == [("rejected",)]


def test_override_and_disclosure_are_not_offered(world: MemoryWorld) -> None:
    task = failed(world)
    request_id, code = _presented(world, task)
    ApprovalStore(world.database, world.content, world.clock).confirm_presented(request_id)
    with pytest.raises(ConflictError, match="local"):
        service(world).approve_presented(request_id, code)
    assert not hasattr(ApplicationService, "approve_disclosure")
    assert not hasattr(ApplicationService, "approve_draft")


def test_approvals_mark_which_entries_telegram_may_decide(world: MemoryWorld) -> None:
    task = awaiting(world)
    app = service(world)
    (entry,) = app.approvals()
    assert (entry.task_id, entry.remote) == (task, False)
    request_id, _ = _presented(world, task)
    ApprovalStore(world.database, world.content, world.clock).confirm_presented(request_id)
    (entry,) = app.approvals()
    assert (entry.request_id, entry.remote) == (request_id, True)


def test_prefix_must_be_unique_and_eight_characters(world: MemoryWorld) -> None:
    app = service(world)
    first = app.submit("synthetic one").task_id
    assert app.resolve_task(first[:8]) == first
    assert app.resolve_task(first.upper()) == first
    for bad in (first[:7], "zzzzzzzz", first + "0"):
        with pytest.raises(ConflictError):
            app.resolve_task(bad)


def test_cancel_stops_workers_only_after_commit(world: MemoryWorld) -> None:
    control = Control()
    app = service(world, control)
    task = app.submit("synthetic").task_id
    app.run_after_commit()
    outcome = app.cancel(task[:8])
    assert outcome.task_id == task and outcome.cancelled
    assert control.stopped == []
    app.run_after_commit()
    assert control.stopped == [task]


def test_tasks_and_history_are_capped_and_newest_first(world: MemoryWorld) -> None:
    app = service(world)
    ids = [app.submit(f"synthetic {n}").task_id for n in range(12)]
    listed = app.tasks(limit=10)
    assert [entry.task_id for entry in listed.entries] == ids[::-1][:10]
    assert listed.more == 2
    app.cancel(ids[0])
    history = app.history(limit=5)
    assert [entry.task_id for entry in history.entries] == [ids[0]]
    assert history.entries[0].status == "Cancelled"


def test_workers_show_slots_and_holds(world: MemoryWorld) -> None:
    capacity = CapacityLimiter()
    slot = capacity.try_reserve("fake-cloud")
    assert slot is not None
    workers = {w.destination_id: w for w in service(world, capacity=capacity).workers()}
    assert workers["fake-cloud"].in_use == 1
    assert workers["fake-local"].in_use == 0
    assert workers["fake-cloud"].vendor == "b"
    assert not workers["fake-cloud"].held


def test_overview_counts(world: MemoryWorld) -> None:
    awaiting(world)
    overview = service(world).overview()
    assert overview.waiting_for_owner == 1
    assert overview.paused is False
