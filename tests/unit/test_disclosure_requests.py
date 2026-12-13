"""Disclosure approval: the owner sees exactly what would be sent, to whom, for what and until
when, and approval issues exactly those grants (R4, D-056, F5)."""

import asyncio
from datetime import timedelta

import pytest

from talos.errors import ConflictError, PolicyError
from talos.gate.service import GateService
from talos.memory.approvals import ApprovalStore
from talos.memory.records import parse_time
from talos.memory.recovery import Memory
from talos.memory.scheduling import WaitReason
from talos.models import Classification
from tests.builders import CLOUD, NOW, REGISTRY
from tests.layout import Layout
from tests.memory_world import MemoryWorld, label
from tests.scheduler_world import SchedulerWorld, build_scheduler
from tests.scheduling_world import owner_version, planned, store_plan

OWNER = "owner"
INTERNAL = label(Classification.INTERNAL)


def gate(world: MemoryWorld, owner: str = OWNER) -> GateService:
    memory = Memory(world.database, world.content, world.records, world.grants, world.journal)
    return GateService(memory, world.clock, owner, registry=REGISTRY)


def scheduler(layout: Layout) -> SchedulerWorld:
    """The test dispatcher judges grants at ``NOW``; the store's clock is set to match, so a
    grant issued here is live when the dispatcher checks it."""
    sched = build_scheduler(layout)
    sched.memory.clock.now = NOW
    return sched


def waiting(layout: Layout, *extra: object) -> tuple[SchedulerWorld, dict[str, str]]:
    sched = scheduler(layout)
    ids = store_plan(sched.memory, planned("w", task_label=INTERNAL), *extra)  # type: ignore[arg-type]
    asyncio.run(sched.scheduler.run_until_idle())
    assert sched.waiting(ids["w"]) == ("awaiting_approval", CLOUD.destination_id)
    return sched, ids


def opened(world: MemoryWorld) -> tuple[str, str, str]:
    rows = world.database.query(
        "SELECT request_id, presentation_digest, state FROM disclosure_requests"
        " ORDER BY presented_at DESC, rowid DESC LIMIT 1"
    )
    request_id, digest, state = rows[0]
    return str(request_id), str(digest)[:12], str(state)


def grant_count(world: MemoryWorld) -> int:
    return int(str(world.database.query("SELECT count(*) FROM grants")[0][0]))


def test_show_lists_destination_purpose_items_and_grants(layout: Layout) -> None:
    sched, ids = waiting(layout)
    text = gate(sched.memory).show_disclosure(ids["w"])
    request_id, code, state = opened(sched.memory)
    assert state == "open"
    assert f"destination {CLOUD.destination_id}" in text and "cloud" in text
    assert "vendor b" in text and "purpose execution" in text
    assert "instruction" in text and "criteria" in text
    assert "synthetic requirements w" in text
    expires = (sched.memory.clock() + timedelta(hours=24)).astimezone()
    assert f"reusable until {expires.strftime('%Y-%m-%d %H:%M %Z')}" in text
    assert "university/deadlines" in text
    assert request_id in text and code in text


def test_approve_issues_exactly_the_presented_grants_and_clears_the_wait(layout: Layout) -> None:
    sched, ids = waiting(layout)
    service = gate(sched.memory)
    text = service.show_disclosure(ids["w"])
    proposed = text.count("reusable until") + text.count("single use until")
    before = grant_count(sched.memory)
    request_id, code, _ = opened(sched.memory)
    issued = service.approve_disclosure(request_id, code)
    assert len(issued) == proposed == 1
    assert grant_count(sched.memory) == before + proposed
    assert sched.memory.database.query(
        "SELECT grant_id FROM disclosure_grants WHERE request_id = ?", (request_id,)
    ) == [(issued[0],)]
    assert sched.waiting(ids["w"]) == (None, None)
    asyncio.run(sched.scheduler.run_until_idle())
    assert sched.state(ids["w"]) == "draft_ready"


def test_changed_request_is_stale(layout: Layout) -> None:
    sched = scheduler(layout)
    ids = store_plan(
        sched.memory, planned("u"), planned("w", "u", inputs=("u",), task_label=INTERNAL)
    )
    asyncio.run(sched.scheduler.run_until_idle())
    assert sched.waiting(ids["w"]) == ("awaiting_approval", CLOUD.destination_id)
    service = gate(sched.memory)
    service.show_disclosure(ids["w"])
    request_id, code, _ = opened(sched.memory)
    owner_version(sched.memory, ids["u"], b"a newer input draft")
    before = grant_count(sched.memory)
    with pytest.raises(ConflictError, match="changed"):
        service.approve_disclosure(request_id, code)
    assert grant_count(sched.memory) == before
    assert sched.waiting(ids["w"]) == ("awaiting_approval", CLOUD.destination_id)


def test_replay_expired_and_wrong_owner_fail(layout: Layout) -> None:
    sched, ids = waiting(layout)
    service = gate(sched.memory)
    service.show_disclosure(ids["w"])
    request_id, code, _ = opened(sched.memory)
    with pytest.raises(ConflictError):
        gate(sched.memory, "someone-else").approve_disclosure(request_id, code)
    with pytest.raises(ConflictError):
        service.approve_disclosure(request_id, "0" * 12 if code != "0" * 12 else "1" * 12)
    service.approve_disclosure(request_id, code)
    with pytest.raises(ConflictError):
        service.approve_disclosure(request_id, code)
    with sched.memory.database.transaction():
        sched.memory.database.execute(
            "UPDATE tasks SET wait_reason = 'awaiting_approval', wait_destination = ?"
            " WHERE task_id = ?",
            (CLOUD.destination_id, ids["w"]),
        )
    service.show_disclosure(ids["w"])
    later_id, later_code, _ = opened(sched.memory)
    sched.memory.clock.advance(hours=24)
    with pytest.raises(ConflictError, match="expired"):
        service.approve_disclosure(later_id, later_code)
    assert opened(sched.memory)[2] == "expired"


def test_draft_and_disclosure_codes_are_not_interchangeable(layout: Layout) -> None:
    from talos.council.levels import ReviewLevel

    sched, ids = waiting(
        layout, planned("x", criteria=("one",), level=ReviewLevel.INDEPENDENT_AND_OWNER)
    )
    service = gate(sched.memory)
    service.show_disclosure(ids["w"])
    disclosure_id, disclosure_code, _ = opened(sched.memory)
    with sched.memory.database.transaction():
        sched.memory.database.execute(
            "UPDATE tasks SET acceptance = 'review_incomplete' WHERE task_id = ?", (ids["x"],)
        )
    review = ApprovalStore(sched.memory.database, sched.memory.content, sched.memory.clock).present(
        ids["x"]
    )
    with pytest.raises(ConflictError):
        service.approve_disclosure(review.request_id, review.code)
    with pytest.raises(ConflictError):
        service.approve(disclosure_id, disclosure_code, override_review=True)
    assert opened(sched.memory)[2] == "open"


def test_disclosure_approval_never_changes_acceptance(layout: Layout) -> None:
    sched, ids = waiting(layout)
    before = sched.memory.database.query("SELECT task_id, acceptance FROM tasks ORDER BY 1")
    service = gate(sched.memory)
    service.show_disclosure(ids["w"])
    request_id, code, _ = opened(sched.memory)
    service.approve_disclosure(request_id, code)
    assert sched.memory.database.query("SELECT task_id, acceptance FROM tasks ORDER BY 1") == (
        before
    )
    assert sched.memory.database.query("SELECT count(*) FROM review_requests") == [(0,)]


@pytest.mark.parametrize("hours", [0, 721])
def test_grant_hours_bounds(layout: Layout, hours: int) -> None:
    sched, ids = waiting(layout)
    with pytest.raises(ConflictError):
        gate(sched.memory).show_disclosure(ids["w"], grant_hours=hours)
    assert sched.memory.database.query("SELECT count(*) FROM disclosure_requests") == [(0,)]


def test_expired_proposed_grant_fails_inside_a_valid_presentation(layout: Layout) -> None:
    sched, ids = waiting(layout)
    service = gate(sched.memory)
    text = service.show_disclosure(ids["w"], grant_hours=1)
    assert "reusable until" in text
    request_id, code, _ = opened(sched.memory)
    before = grant_count(sched.memory)
    sched.memory.clock.advance(hours=2)
    expires = sched.memory.database.query(
        "SELECT expires_at FROM disclosure_requests WHERE request_id = ?", (request_id,)
    )[0][0]
    assert parse_time(expires) > sched.memory.clock()
    with pytest.raises(ConflictError, match="grant"):
        service.approve_disclosure(request_id, code)
    assert grant_count(sched.memory) == before
    assert opened(sched.memory)[2] == "open"
    assert sched.waiting(ids["w"]) == ("awaiting_approval", CLOUD.destination_id)


def test_restricted_task_offers_no_cloud_grant(layout: Layout) -> None:
    sched = scheduler(layout)
    ids = store_plan(sched.memory, planned("w", task_label=label(Classification.RESTRICTED)))
    sched.store.set_waiting(ids["w"], WaitReason.AWAITING_APPROVAL, CLOUD.destination_id)
    with pytest.raises(PolicyError):
        gate(sched.memory).show_disclosure(ids["w"])
    assert sched.memory.database.query("SELECT count(*) FROM disclosure_requests") == [(0,)]


def test_reject_records_the_refusal_and_keeps_waiting(layout: Layout) -> None:
    sched, ids = waiting(layout)
    service = gate(sched.memory)
    service.show_disclosure(ids["w"])
    request_id, code, _ = opened(sched.memory)
    service.reject_disclosure(request_id, code)
    assert opened(sched.memory)[2] == "rejected"
    assert sched.waiting(ids["w"]) == ("awaiting_approval", CLOUD.destination_id)
    with pytest.raises(ConflictError):
        service.approve_disclosure(request_id, code)


def test_cli_disclosure_show_and_approve(
    layout: Layout, capsys: pytest.CaptureFixture[str]
) -> None:
    from talos.__main__ import main
    from tests.unit.test_gate_service import owner_config

    _, ids = waiting(layout)
    layout.write_config(owner_config(layout))
    config = str(layout.config / "talos.toml")

    def run(*arguments: str, registry: object = REGISTRY) -> int:
        return main(
            [*arguments, "--config", config],
            env={},
            package_dir=layout.package,
            registry=registry,  # type: ignore[arg-type]
        )

    from tests.dispatch_world import close_memory

    close_memory()
    assert run("disclosure", "show", ids["w"], registry=None) == 1
    assert "configured destinations" in capsys.readouterr().err
    assert run("review", "inbox") == 0
    assert "disclosure" in capsys.readouterr().out
    assert run("disclosure", "show", ids["w"], "--grant-hours", "48") == 0
    out = capsys.readouterr().out
    line = next(x for x in out.splitlines() if x.startswith("disclosure request "))
    request_id, code = line.split()[2], line.split()[4]
    assert run("disclosure", "approve", request_id, code) == 0
    assert "issued 1 grants" in capsys.readouterr().out
