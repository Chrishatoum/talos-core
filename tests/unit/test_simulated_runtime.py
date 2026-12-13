"""Simulated destinations and workers for `talos serve` (D-060). Nothing here is real."""

import asyncio
import json

from talos.council.criteria import encode_criteria
from talos.council.verdict import parse_verdict
from talos.forge.contract import ProviderRequest
from talos.forge.simulated import SIMULATED_DRAFT, SimulatedWorker, simulated_registry
from talos.models import DestinationKind, Purpose
from talos.nexus.simulated import simulated_routing
from tests.builders import item

DOMAINS = frozenset({"university"})
CATEGORIES = frozenset({"deadlines"})


def _run(purpose: Purpose, *context: bytes) -> str:
    request = ProviderRequest(
        instruction=item(content=b"synthetic owner text"),
        context=tuple(item(content=data) for data in context),
        purpose=purpose,
        max_output_bytes=65536,
    )
    reply = asyncio.run(SimulatedWorker().run(request, lambda event: None))
    return reply.text


def test_registry_has_three_vendors_and_no_real_destination() -> None:
    registry = simulated_registry(DOMAINS, CATEGORIES)
    destinations = {d.destination_id: (d.kind, d.vendor) for d in registry.destinations}
    assert destinations == {
        "sim-local": (DestinationKind.LOCAL_PROCESSOR, "sim-a"),
        "sim-cloud-1": (DestinationKind.CLOUD_PROVIDER, "sim-b"),
        "sim-cloud-2": (DestinationKind.CLOUD_PROVIDER, "sim-c"),
    }
    assert registry.domains == DOMAINS


def test_routing_prefers_the_local_simulated_destination() -> None:
    table = simulated_routing()
    assert table.preference == ("sim-local", "sim-cloud-1", "sim-cloud-2")
    assert set(table.capabilities) == set(table.preference)


def test_simulated_worker_never_echoes_input() -> None:
    text = _run(Purpose.EXECUTION, b"synthetic context")
    assert text == SIMULATED_DRAFT.decode()
    assert "synthetic owner text" not in text
    assert "synthetic context" not in text


def test_reviewer_passes_every_criterion_it_is_sent() -> None:
    criteria = encode_criteria((b"one", b"two", b"three"))
    text = _run(Purpose.REVIEW, b"requirements", criteria, b"draft")
    verdict = parse_verdict(text.encode(), ("c1", "c2", "c3"))
    assert (verdict.outcome.value, verdict.passed) == ("pass", 3)
    assert json.loads(text)["corrections"] == ""


def test_reviewer_without_a_criteria_document_is_inconclusive() -> None:
    assert json.loads(_run(Purpose.REVIEW, b"no criteria here"))["verdict"] == "inconclusive"
