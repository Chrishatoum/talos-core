"""The only route from content to a provider. All data here is synthetic."""

import asyncio
from dataclasses import dataclass
from hashlib import sha256
from typing import Any

import pytest

from talos.errors import ContextAccessError, DispatchError
from talos.forge.contract import (
    EventSink,
    ProviderReply,
    ProviderRequest,
    ProviderStatus,
)
from talos.forge.dispatcher import (
    MAX_INPUT_BYTES,
    MAX_OUTPUT_BYTES,
    Dispatcher,
    DispatchResult,
)
from talos.models import Classification, Purpose, TaskScope, derive_label
from talos.sentinel.authorizer import DisclosureDeniedError
from talos.sentinel.grants import Grants
from talos.sentinel.policy import ReasonCode
from tests.builders import CLOUD, CLOUD_2, LOCAL, TELEGRAM, exact, item, label, standing
from tests.dispatch_world import (
    BUDGET,
    CONTACTS,
    DEADLINES,
    MANIFEST,
    UNLABELLED,
    World,
    build,
    make_request,
    memory_for,
    send,
    wire,
)
from tests.fakes.provider import (
    FakeProvider,
    Scenario,
    raising,
    scenario_provider,
)
from tests.layout import Layout


@pytest.fixture
def world(layout: Layout) -> World:
    return build(layout)


def test_authorized_call_sends_exactly_the_checked_items(world: World) -> None:
    world.store.add(standing())
    inline = item(Classification.PUBLIC, b"inline")
    result = send(world, vault_paths=(DEADLINES,), context=(inline,))
    (sent,) = world.provider.calls
    assert [i.content for i in sent.context] == [
        (world.layout.vault / DEADLINES).read_bytes(),
        b"inline",
    ]
    assert sent.instruction.content == b"synthetic instruction"
    assert result.status is ProviderStatus.SUCCESS
    assert result.output is not None
    assert result.output.content == b"synthetic draft"
    assert (result.destination_id, result.vendor) == (CLOUD.destination_id, CLOUD.vendor)
    assert result.decision is not None
    assert result.decision.allowed


def test_output_inherits_all_inputs_including_the_instruction(world: World) -> None:
    instruction = item(Classification.CONFIDENTIAL, b"i", ("career",), ("contacts",))
    result = send(
        world,
        destination_id=LOCAL.destination_id,
        instruction=instruction,
        vault_paths=(DEADLINES,),
    )
    assert result.output is not None
    assert result.output.label == derive_label([instruction.label, MANIFEST[DEADLINES]])


def test_unlabelled_instruction_is_restricted(world: World) -> None:
    with pytest.raises(DisclosureDeniedError) as caught:
        send(world, instruction=item(None, b"i"))
    assert caught.value.decision.reason is ReasonCode.LOCAL_ONLY
    assert not world.provider.calls


@pytest.mark.parametrize("where", ["instruction", "context", "vault_paths"])
def test_one_blocked_item_blocks_the_call_and_spends_nothing(world: World, where: str) -> None:
    approved = item(Classification.CONFIDENTIAL, b"ok")
    world.store.add(exact(approved.digest))
    blocked = item(Classification.RESTRICTED, b"no")
    cases: dict[str, dict[str, object]] = {
        "instruction": {"instruction": blocked, "context": (approved,)},
        "context": {"context": (approved, blocked)},
        "vault_paths": {"context": (approved,), "vault_paths": (BUDGET,)},
    }
    with pytest.raises(DisclosureDeniedError):
        send(world, **cases[where])
    assert not world.provider.calls
    assert len(world.store.usable()) == 1


@pytest.mark.parametrize("destination", ["unwired-canary", CLOUD_2.destination_id])
def test_unwired_destination_is_unavailable_and_reads_nothing(
    world: World, destination: str
) -> None:
    world.store.add(standing())
    result = send(world, destination_id=destination, vault_paths=("not/listed.md",))
    assert result.status is ProviderStatus.UNAVAILABLE
    assert result.decision is None
    assert "canary" not in repr(result)
    assert result.events == ()
    assert len(world.store.usable()) == 1


@pytest.mark.parametrize(
    "overrides",
    [
        {"context": (item(),) * 32},
        {"timeout_seconds": 0.0},
        {"timeout_seconds": 601.0},
        {"timeout_seconds": float("nan")},
        {"timeout_seconds": float("inf")},
        {"max_output_bytes": 0},
        {"max_output_bytes": MAX_OUTPUT_BYTES + 1},
        {"instruction": item(content=b"")},
        {"context": (item(content=b"\xff"),)},
        {"context": (item(content=b"x" * MAX_INPUT_BYTES),)},
    ],
    ids=[
        "items",
        "zero",
        "long",
        "nan",
        "inf",
        "no-output",
        "big-output",
        "empty",
        "binary",
        "big",
    ],
)
def test_invalid_request_raises_and_spends_nothing(
    world: World, overrides: dict[str, object]
) -> None:
    world.store.add(standing())
    with pytest.raises(DispatchError):
        send(world, **overrides)
    assert not world.provider.calls
    assert len(world.store.usable()) == 1


@pytest.mark.parametrize("destination", [TELEGRAM.destination_id, "unregistered"])
def test_wiring_refuses_telegram_and_unregistered(layout: Layout, destination: str) -> None:
    with pytest.raises(DispatchError):
        wire(layout, {destination: scenario_provider(Scenario.SUCCESS)})


def test_draft_is_returned_but_absent_from_diagnostics(world: World) -> None:
    result = send(world)
    assert "synthetic draft" not in repr(result) + str(result) + result.model_dump_json()


@dataclass
class Fleet:
    """A separate fake provider behind each processor destination."""

    layout: Layout
    store: Grants
    providers: dict[str, FakeProvider]
    dispatcher: Dispatcher

    def send(self, **overrides: Any) -> DispatchResult:
        return asyncio.run(self.dispatcher.dispatch(make_request(**overrides)))

    def nothing_sent(self) -> bool:
        return all(not provider.calls for provider in self.providers.values())


@pytest.fixture
def fleet(layout: Layout) -> Fleet:
    store = memory_for(layout).grants
    providers = {
        d.destination_id: scenario_provider(Scenario.SUCCESS) for d in (LOCAL, CLOUD, CLOUD_2)
    }
    return Fleet(layout, store, providers, wire(layout, providers, store=store))


def test_only_the_named_destination_is_called(fleet: Fleet) -> None:
    fleet.send(destination_id=LOCAL.destination_id, vault_paths=(DEADLINES,))
    called = [name for name, provider in fleet.providers.items() if provider.calls]
    assert called == [LOCAL.destination_id]


@pytest.mark.parametrize("path", [DEADLINES, CONTACTS, BUDGET, UNLABELLED])
def test_private_files_are_not_sent_to_cloud_without_grants(fleet: Fleet, path: str) -> None:
    with pytest.raises(DisclosureDeniedError):
        fleet.send(vault_paths=(path,))
    assert fleet.nothing_sent()


@pytest.mark.parametrize("path", [BUDGET, UNLABELLED])
def test_restricted_and_unclassified_stay_local(fleet: Fleet, path: str) -> None:
    with pytest.raises(DisclosureDeniedError) as caught:
        fleet.send(vault_paths=(path,))
    assert caught.value.decision.reason is ReasonCode.LOCAL_ONLY
    result = fleet.send(destination_id=LOCAL.destination_id, vault_paths=(path,))
    assert result.status is ProviderStatus.SUCCESS


def test_local_only_denial_does_not_fall_back(fleet: Fleet) -> None:
    for destination in (CLOUD, CLOUD_2):
        with pytest.raises(DisclosureDeniedError):
            fleet.send(destination_id=destination.destination_id, vault_paths=(BUDGET,))
    assert fleet.nothing_sent()


def test_unauthorized_domain_is_denied(fleet: Fleet) -> None:
    scope = TaskScope(domains=frozenset({"university"}))
    with pytest.raises(DisclosureDeniedError) as caught:
        fleet.send(destination_id=LOCAL.destination_id, vault_paths=(BUDGET,), scope=scope)
    assert caught.value.decision.reason is ReasonCode.DOMAIN_OUT_OF_SCOPE
    assert fleet.nothing_sent()


def test_editing_a_file_invalidates_its_approval(fleet: Fleet) -> None:
    file = fleet.layout.vault / CONTACTS
    original = file.read_bytes()
    fleet.store.add(exact(sha256(original).hexdigest(), domain="career", category="contacts"))
    file.write_bytes(original + b"added later\n")
    with pytest.raises(DisclosureDeniedError):
        fleet.send(vault_paths=(CONTACTS,))
    assert fleet.nothing_sent()
    file.write_bytes(original)
    fleet.send(vault_paths=(CONTACTS,))
    with pytest.raises(DisclosureDeniedError):
        fleet.send(vault_paths=(CONTACTS,))


def test_reviewer_needs_its_own_authorization(fleet: Fleet) -> None:
    fleet.store.add(standing())
    fleet.send(vault_paths=(DEADLINES,))
    with pytest.raises(DisclosureDeniedError):
        fleet.send(
            destination_id=CLOUD_2.destination_id,
            purpose=Purpose.REVIEW,
            vault_paths=(DEADLINES,),
        )
    assert not fleet.providers[CLOUD_2.destination_id].calls


def test_revocation_applies_to_the_next_call(fleet: Fleet) -> None:
    fleet.store.add(standing())
    fleet.send(vault_paths=(DEADLINES,))
    fleet.store.revoke("s1")
    with pytest.raises(DisclosureDeniedError):
        fleet.send(vault_paths=(DEADLINES,))
    assert len(fleet.providers[CLOUD.destination_id].calls) == 1


@pytest.mark.parametrize("to", [CLOUD.destination_id, LOCAL.destination_id])
def test_repeated_path_is_refused_and_spends_nothing(fleet: Fleet, to: str) -> None:
    digest = sha256((fleet.layout.vault / CONTACTS).read_bytes()).hexdigest()
    for grant_id in ("e1", "e2"):
        fleet.store.add(exact(digest, grant_id=grant_id, domain="career", category="contacts"))
    with pytest.raises(ContextAccessError, match="more than once"):
        fleet.send(destination_id=to, vault_paths=(CONTACTS, CONTACTS))
    assert fleet.nothing_sent()
    assert len(fleet.store.usable()) == 2


def test_identical_files_each_need_their_own_single_use_grant(layout: Layout) -> None:
    copy = "career/synthetic-contacts-copy.md"
    world = build(layout, manifest={**MANIFEST, copy: MANIFEST[CONTACTS]})
    content = (layout.vault / CONTACTS).read_bytes()
    (layout.vault / copy).write_bytes(content)
    digest = sha256(content).hexdigest()
    world.store.add(exact(digest, domain="career", category="contacts"))
    with pytest.raises(DisclosureDeniedError):
        send(world, vault_paths=(CONTACTS, copy))
    assert not world.provider.calls
    world.store.add(exact(digest, grant_id="e2", domain="career", category="contacts"))
    send(world, vault_paths=(CONTACTS, copy))
    assert world.store.usable() == ()


def test_crashing_provider_still_spends_the_single_use_grant(layout: Layout) -> None:
    world = build(layout, raising(RuntimeError("transport failed")))
    digest = sha256((layout.vault / CONTACTS).read_bytes()).hexdigest()
    world.store.add(exact(digest, domain="career", category="contacts"))
    assert send(world, vault_paths=(CONTACTS,)).status is ProviderStatus.PROVIDER_ERROR
    assert world.store.usable() == ()


def test_denials_do_not_log_or_report_content(
    fleet: Fleet, caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str]
) -> None:
    caplog.set_level("DEBUG")
    with pytest.raises(DisclosureDeniedError) as caught:
        fleet.send(vault_paths=(BUDGET,))
    captured = capsys.readouterr()
    everything = (
        str(caught.value)
        + repr(caught.value.decision)
        + caught.value.decision.model_dump_json()
        + caplog.text
        + captured.out
        + captured.err
    )
    assert "Monthly" not in everything
    assert "synthetic-budget" not in everything


def test_provider_cannot_lower_any_label(layout: Layout) -> None:
    """A provider holds copies: tampering reaches neither the draft nor the vault."""

    async def tamper(request: ProviderRequest, emit: EventSink) -> object:
        for received in (request.instruction, *request.context):
            object.__setattr__(received.label, "classification", Classification.PUBLIC)
            object.__setattr__(received, "label", label(Classification.PUBLIC))
        return ProviderReply("synthetic draft")

    world = build(layout, tamper)
    instruction = item(Classification.CONFIDENTIAL, b"i")
    result = send(
        world,
        destination_id=LOCAL.destination_id,
        instruction=instruction,
        vault_paths=(BUDGET,),
    )
    assert result.output is not None
    assert result.output.label.classification is Classification.RESTRICTED
    assert instruction.label.classification is Classification.CONFIDENTIAL
    with pytest.raises(DisclosureDeniedError):
        send(world, vault_paths=(BUDGET,))
