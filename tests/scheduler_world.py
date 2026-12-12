"""A scheduler over fake workers and synthetic plans. Nothing here is real."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from talos.atlas.plan import Role
from talos.forge.capacity import CapacityLimiter
from talos.forge.contract import EventSink, ProviderReply, ProviderRequest
from talos.forge.dispatcher import Dispatcher
from talos.memory.scheduling import SchedulingStore
from talos.memory.verification import VerificationStore
from talos.models import Purpose
from talos.nexus.router import RoutingTable
from talos.nexus.scheduler import Scheduler
from tests.builders import CLOUD, CLOUD_2, LOCAL, REGISTRY
from tests.dispatch_world import memory_for, wire
from tests.fakes.provider import Behaviour, FakeProvider
from tests.layout import Layout
from tests.memory_world import MemoryWorld

ALL_ROLES = frozenset(Role)
TABLE = RoutingTable(
    capabilities={CLOUD.destination_id: ALL_ROLES, LOCAL.destination_id: ALL_ROLES},
    preference=(CLOUD.destination_id, LOCAL.destination_id),
)

REVIEW_TABLE = RoutingTable(
    capabilities={
        CLOUD.destination_id: ALL_ROLES,
        CLOUD_2.destination_id: ALL_ROLES,
        LOCAL.destination_id: ALL_ROLES,
    },
    preference=(CLOUD.destination_id, CLOUD_2.destination_id, LOCAL.destination_id),
)
"""Three vendors: b (fake-cloud), c (fake-cloud-2) and a (fake-local)."""


def reviewing(
    verdicts: Callable[[ProviderRequest], bytes], draft: bytes = b"synthetic draft"
) -> Behaviour:
    """Writes ``draft`` for work and answers review requests with ``verdicts(request)``."""

    async def behaviour(request: ProviderRequest, emit: EventSink) -> object:
        if request.purpose is Purpose.REVIEW:
            return ProviderReply(verdicts(request).decode())
        return ProviderReply(draft.decode())

    return behaviour


def replying(text: Callable[[ProviderRequest], str] | None = None) -> Behaviour:
    async def behaviour(request: ProviderRequest, emit: EventSink) -> object:
        return ProviderReply(text(request) if text else "synthetic draft")

    return behaviour


def instruction(request: ProviderRequest) -> bytes:
    return request.instruction.content


@dataclass
class SchedulerWorld:
    memory: MemoryWorld
    store: SchedulingStore
    capacity: CapacityLimiter
    cloud: FakeProvider
    local: FakeProvider
    cloud_2: FakeProvider
    dispatcher: Dispatcher
    scheduler: Scheduler

    def executions(self) -> list[tuple[Any, ...]]:
        return self.memory.database.query(
            "SELECT task_id, destination_id, state, status FROM executions ORDER BY started_at"
        )

    def state(self, task_id: str) -> str:
        return self.memory.records.task_state(task_id).value

    def waiting(self, task_id: str) -> tuple[Any, ...]:
        facts = self.store.facts(task_id)
        reason = None if facts.wait_reason is None else facts.wait_reason.value
        return (reason, facts.wait_destination)


def build_scheduler(
    layout: Layout,
    *,
    cloud: Behaviour | None = None,
    local: Behaviour | None = None,
    cloud_2: Behaviour | None = None,
    capacity: CapacityLimiter | None = None,
    table: RoutingTable = TABLE,
) -> SchedulerWorld:
    memory = memory_for(layout)
    limiter = capacity or CapacityLimiter()
    cloud_provider = FakeProvider(cloud or replying())
    local_provider = FakeProvider(local or replying())
    cloud_2_provider = FakeProvider(cloud_2 or replying())
    dispatcher = wire(
        layout,
        {
            CLOUD.destination_id: cloud_provider,
            LOCAL.destination_id: local_provider,
            CLOUD_2.destination_id: cloud_2_provider,
        },
        capacity=limiter,
    )
    store = SchedulingStore(memory.database, memory.content, memory.clock)
    verification = VerificationStore(memory.database, memory.content, memory.clock)
    scheduler = Scheduler(
        dispatcher, store, memory.records, REGISTRY, table, limiter, memory.clock, verification
    )
    return SchedulerWorld(
        memory,
        store,
        limiter,
        cloud_provider,
        local_provider,
        cloud_2_provider,
        dispatcher,
        scheduler,
    )
