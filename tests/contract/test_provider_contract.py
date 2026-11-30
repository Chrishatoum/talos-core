"""The suite every provider adapter must pass: in-process fakes and a fake program.

A later adapter joins by adding one harness to ``FACTORIES``.
"""

import asyncio
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

import pytest

from talos.forge.capacity import CapacityLimiter
from talos.forge.contract import EventKind, Provider, ProviderStatus
from talos.forge.dispatcher import DispatchResult
from talos.forge.subprocess_provider import SubprocessProvider
from tests.builders import CLOUD, LOCAL
from tests.dispatch_world import make_request, wire
from tests.execution_world import ExecutionWorld
from tests.fakes.provider import Scenario, scenario_provider
from tests.layout import Layout
from tests.process_world import fake_spec


@dataclass
class Harness:
    capacity: CapacityLimiter
    provider: Callable[[Scenario, str], Provider]
    timeouts: Mapping[Scenario, float]


def in_process(request: pytest.FixtureRequest) -> Harness:
    return Harness(
        CapacityLimiter(),
        lambda scenario, destination: scenario_provider(scenario),
        dict.fromkeys(Scenario, 0.05),
    )


MODES = {
    Scenario.SUCCESS: "reply",
    Scenario.TIMEOUT: "hang",
    Scenario.MALFORMED: "empty",
    Scenario.RATE_LIMITED: "exit-3",
    Scenario.AUTH_ERROR: "exit-4",
    Scenario.UNAVAILABLE: "exit-5",
}


def subprocess_fake(request: pytest.FixtureRequest) -> Harness:
    world: ExecutionWorld = request.getfixturevalue("execution")
    executor = world.executor()

    def provider(scenario: Scenario, destination: str) -> Provider:
        spec = fake_spec(MODES[scenario], world.pid_dir, destination_id=destination)
        return SubprocessProvider(spec, executor)

    # Starting real processes takes time; only the timeout scenario should reach its limit.
    timeouts = {**dict.fromkeys(Scenario, 10.0), Scenario.TIMEOUT: 0.5}
    return Harness(world.capacity, provider, timeouts)


FACTORIES: dict[str, Callable[[Any], Harness]] = {
    "fake": in_process,
    "subprocess": subprocess_fake,
}

EXPECTED = {
    Scenario.SUCCESS: ProviderStatus.SUCCESS,
    Scenario.TIMEOUT: ProviderStatus.TIMEOUT,
    Scenario.MALFORMED: ProviderStatus.MALFORMED_RESPONSE,
    Scenario.RATE_LIMITED: ProviderStatus.RATE_LIMITED,
    Scenario.AUTH_ERROR: ProviderStatus.AUTH_ERROR,
    Scenario.UNAVAILABLE: ProviderStatus.UNAVAILABLE,
}


@pytest.fixture(params=sorted(FACTORIES))
def harness(request: pytest.FixtureRequest) -> Harness:
    return FACTORIES[request.param](request)


def test_every_scenario_has_an_expectation() -> None:
    assert set(EXPECTED) == set(Scenario) == set(MODES)


@pytest.mark.parametrize("scenario", list(Scenario))
def test_scenario_outcome(layout: Layout, harness: Harness, scenario: Scenario) -> None:
    provider = harness.provider(scenario, CLOUD.destination_id)
    dispatcher = wire(layout, {CLOUD.destination_id: provider}, capacity=harness.capacity)
    request = make_request(timeout_seconds=harness.timeouts[scenario])
    result = asyncio.run(dispatcher.dispatch(request))
    assert result.status is EXPECTED[scenario]
    assert (result.output is not None) is (scenario is Scenario.SUCCESS)
    assert result.usage is None
    assert result.retry_after_seconds is None
    assert result.events[0].kind is EventKind.STARTED
    assert result.events[-1].kind is EventKind.FINISHED
    assert not result.destination_held
    assert harness.capacity.try_reserve(CLOUD.destination_id) is not None


def test_service_survives_a_failing_provider(layout: Layout, harness: Harness) -> None:
    dispatcher = wire(
        layout,
        {
            CLOUD.destination_id: harness.provider(Scenario.UNAVAILABLE, CLOUD.destination_id),
            LOCAL.destination_id: harness.provider(Scenario.SUCCESS, LOCAL.destination_id),
        },
        capacity=harness.capacity,
    )

    async def both() -> tuple[DispatchResult, DispatchResult]:
        timeout = harness.timeouts[Scenario.SUCCESS]
        first = await dispatcher.dispatch(make_request(timeout_seconds=max(timeout, 1.0)))
        second = await dispatcher.dispatch(
            make_request(destination_id=LOCAL.destination_id, timeout_seconds=max(timeout, 1.0))
        )
        return first, second

    first, second = asyncio.run(both())
    assert first.status is ProviderStatus.UNAVAILABLE
    assert second.status is ProviderStatus.SUCCESS
