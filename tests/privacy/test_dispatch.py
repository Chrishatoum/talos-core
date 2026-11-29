"""The only route from content to a provider. All data here is synthetic."""

import pytest

from talos.errors import DispatchError
from talos.forge.contract import ProviderStatus
from talos.forge.dispatcher import MAX_INPUT_BYTES, MAX_OUTPUT_BYTES
from talos.models import Classification, derive_label
from talos.sentinel.authorizer import DisclosureDeniedError
from talos.sentinel.policy import ReasonCode
from tests.builders import CLOUD, CLOUD_2, LOCAL, TELEGRAM, exact, item, standing
from tests.dispatch_world import BUDGET, DEADLINES, MANIFEST, World, build, send, wire
from tests.fakes.provider import Scenario, scenario_provider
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
