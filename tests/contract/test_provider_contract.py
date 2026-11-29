"""The suite every provider adapter must pass. Only fakes exist in Phase 1.

A later adapter joins by adding one factory to ``FACTORIES``.
"""

import asyncio
from collections.abc import Callable

import pytest

from talos.forge.contract import EventKind, Provider, ProviderStatus
from talos.forge.dispatcher import DispatchResult
from tests.builders import CLOUD, LOCAL
from tests.dispatch_world import make_request, wire
from tests.fakes.provider import Scenario, scenario_provider
from tests.layout import Layout

ProviderFactory = Callable[[Scenario], Provider]
FACTORIES: dict[str, ProviderFactory] = {"fake": scenario_provider}

EXPECTED = {
    Scenario.SUCCESS: ProviderStatus.SUCCESS,
    Scenario.TIMEOUT: ProviderStatus.TIMEOUT,
    Scenario.MALFORMED: ProviderStatus.MALFORMED_RESPONSE,
    Scenario.RATE_LIMITED: ProviderStatus.RATE_LIMITED,
    Scenario.AUTH_ERROR: ProviderStatus.AUTH_ERROR,
    Scenario.UNAVAILABLE: ProviderStatus.UNAVAILABLE,
}


@pytest.fixture(params=sorted(FACTORIES))
def factory(request: pytest.FixtureRequest) -> ProviderFactory:
    return FACTORIES[request.param]


def run_with(layout: Layout, provider: Provider, timeout_seconds: float) -> DispatchResult:
    dispatcher = wire(layout, {CLOUD.destination_id: provider})
    return asyncio.run(dispatcher.dispatch(make_request(timeout_seconds=timeout_seconds)))


def test_every_scenario_has_an_expectation() -> None:
    assert set(EXPECTED) == set(Scenario)


@pytest.mark.parametrize("scenario", list(Scenario))
def test_scenario_outcome(layout: Layout, factory: ProviderFactory, scenario: Scenario) -> None:
    result = run_with(layout, factory(scenario), timeout_seconds=0.05)
    assert result.status is EXPECTED[scenario]
    assert (result.output is not None) is (scenario is Scenario.SUCCESS)
    assert result.usage is None
    assert result.retry_after_seconds is None
    assert result.events[0].kind is EventKind.STARTED
    assert result.events[-1].kind is EventKind.FINISHED


def test_service_survives_a_failing_provider(layout: Layout, factory: ProviderFactory) -> None:
    dispatcher = wire(
        layout,
        {
            CLOUD.destination_id: factory(Scenario.UNAVAILABLE),
            LOCAL.destination_id: factory(Scenario.SUCCESS),
        },
    )

    async def both() -> tuple[DispatchResult, DispatchResult]:
        first = await dispatcher.dispatch(make_request())
        second = await dispatcher.dispatch(make_request(destination_id=LOCAL.destination_id))
        return first, second

    first, second = asyncio.run(both())
    assert first.status is ProviderStatus.UNAVAILABLE
    assert second.status is ProviderStatus.SUCCESS
