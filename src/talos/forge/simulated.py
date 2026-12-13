"""Simulated destinations and workers for `talos serve` in Phase 7 (D-060).

Three simulated vendors so that independent review can run. The worker never contacts
anything, never echoes what it receives, and reports no usage. Real providers stay
disabled until the isolation gate.
"""

import json

from talos.forge.contract import EventSink, ProviderReply, ProviderRequest
from talos.models import Destination, DestinationKind, Purpose
from talos.sentinel.registry import PolicyRegistry

SIMULATED_DRAFT = (
    b"Simulated draft. A TALOS simulated worker wrote this placeholder; it holds no submitted "
    b"text and no real analysis."
)
SIM_LOCAL = Destination(
    destination_id="sim-local", kind=DestinationKind.LOCAL_PROCESSOR, vendor="sim-a"
)
SIM_CLOUD_1 = Destination(
    destination_id="sim-cloud-1", kind=DestinationKind.CLOUD_PROVIDER, vendor="sim-b"
)
SIM_CLOUD_2 = Destination(
    destination_id="sim-cloud-2", kind=DestinationKind.CLOUD_PROVIDER, vendor="sim-c"
)
SIMULATED_DESTINATIONS = (SIM_LOCAL, SIM_CLOUD_1, SIM_CLOUD_2)


def simulated_registry(domains: frozenset[str], categories: frozenset[str]) -> PolicyRegistry:
    return PolicyRegistry(
        domains=domains, categories=categories, destinations=SIMULATED_DESTINATIONS
    )


def _criterion_ids(request: ProviderRequest) -> tuple[str, ...] | None:
    for context in request.context:
        try:
            document = json.loads(context.content)
            ids = tuple(str(entry["id"]) for entry in document["criteria"])
        except (ValueError, TypeError, KeyError):
            continue
        if ids:
            return ids
    return None


class SimulatedWorker:
    """Deterministic: a fixed draft for work, an all-pass verdict for review."""

    async def run(self, request: ProviderRequest, emit: EventSink) -> ProviderReply:
        if request.purpose is not Purpose.REVIEW:
            return ProviderReply(SIMULATED_DRAFT.decode())
        ids = _criterion_ids(request)
        reply: dict[str, object]
        if ids is None:
            reply = {"verdict": "inconclusive", "criteria": [], "corrections": ""}
        else:
            reply = {
                "verdict": "pass",
                "criteria": [{"id": identifier, "result": "pass"} for identifier in ids],
                "corrections": "",
            }
        return ProviderReply(json.dumps(reply))
