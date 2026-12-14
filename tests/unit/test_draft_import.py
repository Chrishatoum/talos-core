"""Importing the owner's edit as a new version (R2, R6, F1, F4)."""

from collections.abc import Iterator
from pathlib import Path

import pytest

from talos.council.checks import MAX_DRAFT_BYTES
from talos.errors import ConflictError
from talos.forge.contract import ProviderStatus
from talos.forge.journal import AttemptOutcome
from talos.gate.service import GateService
from talos.gate.workspace import GitRunner, Workspace, find_git
from talos.memory.approvals import ApprovalStore
from talos.memory.recovery import Memory
from talos.models import Classification, ContentItem
from talos.nexus.status import task_status
from tests.memory_world import MemoryWorld, label, memory_world
from tests.scheduling_world import finish_with_draft, goal_of, start_attempt
from tests.unit.test_review_step import L, plan, review, review_task, step, task, verdict
from tests.unit.test_workspace import git_out

OWNER = "owner"
GIT = find_git()
EDIT = b"the owner's synthetic edit\n"


@pytest.fixture
def world(tmp_path: Path) -> Iterator[MemoryWorld]:
    with memory_world(tmp_path / "state") as built:
        yield built


def gate(world: MemoryWorld) -> GateService:
    memory = Memory(world.database, world.content, world.records, world.grants, world.journal)
    space = Workspace(world.state / "workspace", None if GIT is None else GitRunner(GIT))
    return GateService(memory, world.clock, OWNER, space)


def status(world: MemoryWorld, task_id: str) -> str:
    from talos.memory.scheduling import SchedulingStore

    facts = SchedulingStore(world.database, world.content, world.clock).facts(task_id)
    return task_status(facts, lambda destination: False, None)


def edited(world: MemoryWorld, task_id: str, data: bytes = EDIT) -> Path:
    path = gate(world).checkout(task_id)
    path.write_bytes(data)
    return path


def finished(world: MemoryWorld, level: L) -> dict[str, str]:
    ids = plan(world, level)
    finish_with_draft(world, ids["w"], b"provider draft\n")
    return ids


def versions(world: MemoryWorld, task_id: str) -> list[tuple[object, ...]]:
    return world.database.query(
        "SELECT origin, destination_id, vendor, decision_id FROM executions"
        " WHERE task_id = ? ORDER BY attempt",
        (task_id,),
    )


def test_import_creates_an_owner_version_and_never_approves(world: MemoryWorld) -> None:
    ids = finished(world, L.NONE)
    step(world).advance()
    assert task(world, ids["w"])[1] == "accepted"
    edited(world, ids["w"])
    execution = gate(world).import_draft(ids["w"])
    assert versions(world, ids["w"])[-1] == ("owner", "owner", "owner", None)
    assert world.database.query(
        "SELECT kind, source_execution FROM attempt_sources WHERE execution_id = ?", (execution,)
    ) == [("previous_draft", versions_ids(world, ids["w"])[0])]
    assert status(world, ids["w"]) == "Your edit · checking"
    step(world).advance()
    assert task(world, ids["w"])[1] == "awaiting_owner"
    assert status(world, ids["w"]) == "Your edit · awaiting your approval"


def versions_ids(world: MemoryWorld, task_id: str) -> list[str]:
    return [
        str(r[0])
        for r in world.database.query(
            "SELECT execution_id FROM executions WHERE task_id = ? ORDER BY attempt", (task_id,)
        )
    ]


def test_import_invalidates_verification_and_supersedes_requests(world: MemoryWorld) -> None:
    ids = finished(world, L.INDEPENDENT_AND_OWNER)
    step(world).advance()
    review(world, verdict())
    request = ApprovalStore(world.database, world.content, world.clock).present(ids["w"])
    edited(world, ids["w"])
    gate(world).import_draft(ids["w"])
    assert world.database.query(
        "SELECT count(*) FROM verifications WHERE task_id = ? AND invalidated_at IS NULL",
        (ids["w"],),
    ) == [(0,)]
    assert world.database.query(
        "SELECT state FROM review_requests WHERE request_id = ?", (request.request_id,)
    ) == [("superseded",)]


def test_import_cancels_a_pending_review_task(world: MemoryWorld) -> None:
    ids = finished(world, L.INDEPENDENT)
    step(world).advance()
    old_review = review_task(world)
    edited(world, ids["w"])
    gate(world).import_draft(ids["w"])
    assert world.records.task_state(old_review).value == "cancelled"


def test_import_cancels_a_running_review_task_and_its_reply_is_stale(world: MemoryWorld) -> None:
    ids = finished(world, L.INDEPENDENT)
    step(world).advance()
    old_review = review_task(world)
    attempt = start_attempt(world, old_review)
    edited(world, ids["w"])
    gate(world).import_draft(ids["w"])
    assert world.database.query(
        "SELECT cancel_requested_at IS NOT NULL FROM tasks WHERE task_id = ?", (old_review,)
    ) == [(1,)]
    world.journal.finish(
        attempt,
        AttemptOutcome(
            status=ProviderStatus.SUCCESS,
            output=ContentItem(label=label(Classification.PUBLIC), content=verdict()),
        ),
    )
    step(world).advance()
    assert world.database.query(
        "SELECT outcome FROM review_replies WHERE review_execution = ?", (attempt,)
    ) == [("stale",)]
    assert task(world, ids["w"])[1] == "under_review"  # the owner's version, reviewed anew
    assert review_task(world) != old_review


def test_import_refuses_stale_base(world: MemoryWorld) -> None:
    ids = finished(world, L.NONE)
    step(world).advance()
    path = edited(world, ids["w"])
    from tests.scheduling_world import owner_version

    owner_version(world, ids["w"], b"someone else's newer version\n")
    with pytest.raises(ConflictError, match="changed since you checked it out"):
        gate(world).import_draft(ids["w"])
    assert path.read_bytes() == EDIT


def test_import_refuses_after_a_downstream_work_task_started(world: MemoryWorld) -> None:
    ids = finished(world, L.NONE)
    step(world).advance()
    start_attempt(world, ids["d"])
    edited(world, ids["w"])
    count = len(versions(world, ids["w"]))
    with pytest.raises(ConflictError, match="downstream"):
        gate(world).import_draft(ids["w"])
    assert len(versions(world, ids["w"])) == count


def test_edit_after_a_completed_independent_review_succeeds(world: MemoryWorld) -> None:
    ids = finished(world, L.INDEPENDENT_AND_OWNER)
    step(world).advance()
    reviewer = review_task(world)
    review(world, verdict())
    assert world.records.task_state(reviewer).value == "draft_ready"
    assert world.database.query(
        "SELECT count(*) FROM executions WHERE task_id = ?", (ids["d"],)
    ) == [(0,)]
    edited(world, ids["w"])
    gate(world).import_draft(ids["w"])
    assert versions(world, ids["w"])[-1][0] == "owner"


@pytest.mark.skipif(GIT is None, reason="no git executable on this host")
def test_checkpoint_holds_the_stored_bytes_when_the_file_changes_during_import(
    world: MemoryWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    ids = finished(world, L.NONE)
    step(world).advance()
    service = gate(world)
    service.authorize(goal_of(world, ids["w"]))
    path = edited(world, ids["w"])
    original = world.content.write

    def racing_write(content: bytes) -> str:
        path.write_bytes(b"the editor saved again\n")
        return original(content)

    monkeypatch.setattr(world.content, "write", racing_write)
    gate(world).import_draft(ids["w"])
    monkeypatch.undo()
    assert git_out(path.parent, "show", f"main:{ids['w']}.md") == EDIT.decode()
    assert path.read_bytes() == b"the editor saved again\n"
    with pytest.raises(ConflictError, match="--discard-edits"):
        gate(world).checkout(ids["w"])


@pytest.mark.parametrize("data", [b"provider draft\n", b"", b"x" * (MAX_DRAFT_BYTES + 1)])
def test_import_refuses_unchanged_empty_and_oversized_files(
    world: MemoryWorld, data: bytes
) -> None:
    ids = finished(world, L.NONE)
    step(world).advance()
    edited(world, ids["w"], data)
    with pytest.raises(ConflictError):
        gate(world).import_draft(ids["w"])
    assert len(versions(world, ids["w"])) == 1


def test_import_refuses_while_a_revision_runs(world: MemoryWorld) -> None:
    ids = plan(world, L.INDEPENDENT, budget=2)
    finish_with_draft(world, ids["w"], b"provider draft\n")
    step(world).advance()
    edited(world, ids["w"])
    review(world, verdict("fail", "fail", "fix c2"))
    assert task(world, ids["w"])[0] == "pending"
    with pytest.raises(ConflictError):
        gate(world).import_draft(ids["w"])


def test_classification_may_rise_never_fall(world: MemoryWorld) -> None:
    ids = plan(world, L.NONE)
    finish_with_draft(
        world, ids["w"], b"provider draft\n", draft_label=label(Classification.INTERNAL)
    )
    step(world).advance()
    edited(world, ids["w"])
    with pytest.raises(ConflictError):
        gate(world).import_draft(ids["w"], Classification.PUBLIC)
    execution = gate(world).import_draft(ids["w"], Classification.CONFIDENTIAL)
    assert world.database.query(
        "SELECT classification FROM artifacts WHERE execution_id = ?", (execution,)
    ) == [("confidential",)]


@pytest.mark.skipif(GIT is None, reason="no git executable on this host")
def test_original_version_stays_readable_and_committed(world: MemoryWorld) -> None:
    ids = finished(world, L.NONE)
    step(world).advance()
    service = gate(world)
    service.authorize(goal_of(world, ids["w"]))
    path = edited(world, ids["w"])
    service.import_draft(ids["w"])
    assert service.show(ids["w"], version=1).endswith("provider draft\n")
    log = git_out(path.parent, "log", "--format=%s").splitlines()
    assert [line.split()[2:5] for line in log] == [["v2", "by", "owner"], ["v1", "by", "TALOS"]]
    assert git_out(path.parent, "show", f"main~1:{ids['w']}.md") == "provider draft\n"


def test_edit_then_approve_separately(world: MemoryWorld) -> None:
    from talos.council.checks import StructureChecks

    ids = plan(world, L.CHECKS, checks=StructureChecks(max_bytes=100))
    finish_with_draft(world, ids["w"], b"provider draft\n")
    step(world).advance()
    edited(world, ids["w"])
    gate(world).import_draft(ids["w"])
    step(world).advance()
    assert status(world, ids["w"]) == "Your edit · awaiting your approval"
    approvals = ApprovalStore(world.database, world.content, world.clock)
    request = approvals.present(ids["w"])
    approvals.approve(request.request_id, request.code, OWNER)
    assert status(world, ids["w"]) == "Approved by you · not verified"


def test_cli_draft_import(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    from talos.memory.recovery import open_memory
    from tests.layout import make_layout
    from tests.unit.test_gate_service import owner_config, run
    from tests.unit.test_task_commands import world_of

    layout = make_layout(tmp_path / "install")
    layout.write_config(owner_config(layout))
    memory = open_memory(layout.state)
    world = world_of(layout, memory)
    ids = finished(world, L.NONE)
    step(world).advance()
    memory.close()
    assert run(layout, "draft", "checkout", ids["w"]) == 0
    path = Path(capsys.readouterr().out.split("wrote ", 1)[1].strip())
    path.write_bytes(EDIT)
    assert run(layout, "draft", "import", ids["w"], "--classification", "internal") == 0
    assert "nothing is approved" in capsys.readouterr().out
    assert run(layout, "draft", "import", ids["w"]) == 1
    assert "no changes" in capsys.readouterr().err
