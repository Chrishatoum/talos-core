"""Deterministic routing on the effective label, capabilities and destination pauses."""

from datetime import UTC, datetime, timedelta

from talos.atlas.plan import Role
from talos.memory.records import TaskState
from talos.memory.scheduling import DestinationState, TaskFacts
from talos.models import Classification, ContentLabel
from talos.nexus.router import Route, RoutingTable, route
from tests.builders import CLOUD, CLOUD_2, DISABLED, LOCAL, REGISTRY, TELEGRAM, label

NOW = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)
ALL_ROLES = frozenset(Role)
TABLE = RoutingTable(
    capabilities={
        LOCAL.destination_id: ALL_ROLES,
        CLOUD.destination_id: ALL_ROLES,
        CLOUD_2.destination_id: ALL_ROLES,
        TELEGRAM.destination_id: ALL_ROLES,
        DISABLED.destination_id: ALL_ROLES,
    },
    preference=(CLOUD.destination_id, CLOUD_2.destination_id, LOCAL.destination_id),
)


def facts(role: str = "writer", scope: tuple[str, ...] = ("university",)) -> TaskFacts:
    return TaskFacts(
        task_id="a" * 32,
        goal_id="b" * 32,
        role=role,
        label=label(Classification.PUBLIC),
        state=TaskState.PENDING,
        priority=1,
        scope=frozenset(scope),
        created_at=NOW,
        ready_since=None,
        wait_reason=None,
        wait_destination=None,
        cancel_requested=False,
        own_content_intact=True,
        dependencies=(),
        inputs=(),
    )


def go(
    effective: ContentLabel,
    *,
    table: RoutingTable = TABLE,
    states: dict[str, DestinationState] | None = None,
    task: TaskFacts | None = None,
) -> Route:
    return route(task or facts(), effective, REGISTRY, table, states or {}, NOW)


def paused(destination: str, until: datetime | None = None) -> DestinationState:
    return DestinationState(
        destination_id=destination,
        state="cooling" if until else "paused",
        until=until,
        reason="unavailable" if until else "auth_error",
    )


def test_public_goes_to_the_first_preferred() -> None:
    assert go(label(Classification.PUBLIC)) == Route(CLOUD.destination_id, "chosen")


def test_restricted_effective_label_routes_local_only() -> None:
    assert go(label(Classification.RESTRICTED)) == Route(LOCAL.destination_id, "chosen")


def test_unlabelled_input_routes_local_only() -> None:
    assert go(label(None)) == Route(LOCAL.destination_id, "chosen")


def test_no_local_processor_means_no_destination_never_cloud() -> None:
    table = RoutingTable(capabilities=TABLE.capabilities, preference=TABLE.preference)
    no_local = RoutingTable(
        capabilities={k: v for k, v in table.capabilities.items() if k != LOCAL.destination_id},
        preference=table.preference,
    )
    assert go(label(Classification.RESTRICTED), table=no_local) == Route(None, "no_destination")


def test_capability_filter() -> None:
    table = RoutingTable(
        capabilities={
            CLOUD.destination_id: frozenset({Role.REVIEWER}),
            LOCAL.destination_id: ALL_ROLES,
        },
        preference=TABLE.preference,
    )
    assert go(label(Classification.PUBLIC), table=table) == Route(LOCAL.destination_id, "chosen")
    assert go(label(Classification.PUBLIC), table=table, task=facts(role="astrologer")) == Route(
        None, "no_destination"
    )


def test_paused_and_cooling_are_skipped_and_expired_cooling_is_not() -> None:
    states = {
        CLOUD.destination_id: paused(CLOUD.destination_id),
        CLOUD_2.destination_id: paused(CLOUD_2.destination_id, NOW + timedelta(minutes=1)),
    }
    assert go(label(Classification.PUBLIC), states=states) == Route(LOCAL.destination_id, "chosen")
    states[CLOUD_2.destination_id] = paused(CLOUD_2.destination_id, NOW)
    assert go(label(Classification.PUBLIC), states=states) == Route(
        CLOUD_2.destination_id, "chosen"
    )


def test_all_eligible_paused_waits_on_the_first_dropped() -> None:
    states = {LOCAL.destination_id: paused(LOCAL.destination_id)}
    assert go(label(Classification.RESTRICTED), states=states) == Route(
        LOCAL.destination_id, "destination_paused"
    )


def test_preference_then_id_order() -> None:
    table = RoutingTable(capabilities=TABLE.capabilities, preference=(LOCAL.destination_id,))
    assert go(label(Classification.PUBLIC), table=table) == Route(LOCAL.destination_id, "chosen")
    unpreferred = RoutingTable(capabilities=TABLE.capabilities, preference=())
    assert go(label(Classification.PUBLIC), table=unpreferred) == Route(
        CLOUD.destination_id, "chosen"
    )  # "fake-cloud" sorts before "fake-cloud-2" and "fake-local"


def test_scope_failure_is_policy_blocked() -> None:
    assert go(label(Classification.PUBLIC, domains=("career",))) == Route(None, "policy_blocked")
    assert go(label(Classification.PUBLIC), task=facts(scope=())) == Route(None, "policy_blocked")


def test_disabled_and_telegram_are_excluded() -> None:
    table = RoutingTable(
        capabilities={
            TELEGRAM.destination_id: ALL_ROLES,
            DISABLED.destination_id: ALL_ROLES,
            "unregistered": ALL_ROLES,
        },
        preference=(TELEGRAM.destination_id, DISABLED.destination_id, "unregistered"),
    )
    assert go(label(Classification.PUBLIC), table=table) == Route(None, "no_destination")
