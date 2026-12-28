from __future__ import annotations

import heapq
import re
from collections.abc import Sequence
from dataclasses import dataclass

from order_fulfillment.domain.common.money import Money
from order_fulfillment.domain.shipping.errors import InvalidShippingSetupError, NoRouteError

_CODE = re.compile(r"[A-Z0-9][A-Z0-9-]*")


def require_code(code: str, what: str) -> str:
    if not _CODE.fullmatch(code):
        raise InvalidShippingSetupError(f"invalid {what} code: {code!r}")
    return code


def require_name(name: str, what: str) -> str:
    if not name.strip():
        raise InvalidShippingSetupError(f"{what} name must not be empty")
    return name


@dataclass(frozen=True, slots=True)
class Hub:
    """A sorting centre of the carrier network; parcels travel between hubs along lanes."""

    code: str
    name: str

    def __post_init__(self) -> None:
        require_code(self.code, "hub")
        require_name(self.name, "hub")


@dataclass(frozen=True, slots=True)
class Lane:
    """A direct, one-way connection between two hubs with its cost per parcel and its transit time."""

    origin: str
    destination: str
    cost: Money
    transit_days: int

    def __post_init__(self) -> None:
        if self.origin == self.destination:
            raise InvalidShippingSetupError("a lane must connect two different hubs")
        if self.cost.is_negative():
            raise InvalidShippingSetupError(f"lane cost must not be negative, got {self.cost.cents} cents")
        if type(self.transit_days) is not int or self.transit_days < 0:
            raise InvalidShippingSetupError(f"transit days must be a non-negative integer, got {self.transit_days!r}")


@dataclass(frozen=True, slots=True)
class Route:
    """The hubs a parcel passes, from origin to destination, with the summed cost and transit days of the lanes."""

    hubs: tuple[str, ...]
    cost: Money
    transit_days: int


def cheapest_route(lanes: Sequence[Lane], origin: str, destination: str, currency: str) -> Route:
    """Finds the route with the lowest cost from ``origin`` to ``destination`` (Dijkstra's algorithm).

    Among routes of equal cost the one with fewer transit days wins, then the one with fewer lanes, then the one whose
    hub codes come first alphabetically. A parcel that starts at its destination hub needs no lane at all. Raises
    ``NoRouteError`` if the lanes do not connect the two hubs.
    """
    outgoing: dict[str, list[Lane]] = {}
    for lane in lanes:
        outgoing.setdefault(lane.origin, []).append(lane)

    frontier: list[tuple[int, int, int, tuple[str, ...]]] = [(0, 0, 0, (origin,))]
    settled: set[str] = set()
    while frontier:
        cost, days, hops, path = heapq.heappop(frontier)
        hub = path[-1]
        if hub in settled:
            continue
        settled.add(hub)
        if hub == destination:
            return Route(path, Money(cost, currency), days)
        for lane in outgoing.get(hub, ()):
            if lane.destination not in settled:
                entry = (cost + lane.cost.cents, days + lane.transit_days, hops + 1, (*path, lane.destination))
                heapq.heappush(frontier, entry)
    raise NoRouteError(origin, destination)
