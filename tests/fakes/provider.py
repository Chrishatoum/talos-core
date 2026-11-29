"""Deterministic fake providers. They never leave the process.

Behaviours may hand back deliberately wrong values: the dispatcher treats a provider as
untrusted, so tests must be able to break the contract.
"""

import asyncio
from collections.abc import Awaitable, Callable
from enum import StrEnum
from typing import cast

from talos.forge.contract import (
    EventSink,
    ProviderEvent,
    ProviderFailure,
    ProviderReply,
    ProviderRequest,
    ProviderStatus,
)

Behaviour = Callable[[ProviderRequest, EventSink], Awaitable[object]]


class FakeProvider:
    def __init__(self, behaviour: Behaviour) -> None:
        self._behaviour = behaviour
        self.calls: list[ProviderRequest] = []
        self.cancelled = False

    async def run(self, request: ProviderRequest, emit: EventSink) -> ProviderReply:
        self.calls.append(request)
        try:
            return cast(ProviderReply, await self._behaviour(request, emit))
        except asyncio.CancelledError:
            self.cancelled = True
            raise


def returning(value: object, *events: object) -> Behaviour:
    async def behaviour(request: ProviderRequest, emit: EventSink) -> object:
        for event in events:
            emit(cast(ProviderEvent, event))
        return value

    return behaviour


def raising(error: BaseException) -> Behaviour:
    async def behaviour(request: ProviderRequest, emit: EventSink) -> object:
        raise error

    return behaviour


def hanging() -> Behaviour:
    async def behaviour(request: ProviderRequest, emit: EventSink) -> object:
        await asyncio.Event().wait()
        return None

    return behaviour


class FakeClock:
    def __init__(self) -> None:
        self._now = 0.0

    def __call__(self) -> float:
        return self._now

    def advance(self, seconds: float) -> None:
        self._now += seconds


class Scenario(StrEnum):
    SUCCESS = "success"
    TIMEOUT = "timeout"
    MALFORMED = "malformed"
    RATE_LIMITED = "rate_limited"
    AUTH_ERROR = "auth_error"
    UNAVAILABLE = "unavailable"


def scenario_provider(scenario: Scenario) -> FakeProvider:
    match scenario:
        case Scenario.SUCCESS:
            return FakeProvider(returning(ProviderReply("synthetic draft")))
        case Scenario.TIMEOUT:
            return FakeProvider(hanging())
        case Scenario.MALFORMED:
            return FakeProvider(returning("not a reply"))
        case _:
            return FakeProvider(raising(ProviderFailure(ProviderStatus(scenario.value))))
