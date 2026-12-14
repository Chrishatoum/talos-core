"""Routing for the simulated runtime (D-060): local first, then the two simulated clouds."""

from talos.atlas.plan import Role
from talos.forge.simulated import SIMULATED_DESTINATIONS
from talos.nexus.router import RoutingTable


def simulated_routing() -> RoutingTable:
    ids = tuple(destination.destination_id for destination in SIMULATED_DESTINATIONS)
    return RoutingTable(capabilities=dict.fromkeys(ids, frozenset(Role)), preference=ids)
