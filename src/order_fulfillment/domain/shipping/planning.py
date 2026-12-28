from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from order_fulfillment.domain.common.money import Money
from order_fulfillment.domain.shipping.calendar import BusinessCalendar
from order_fulfillment.domain.shipping.errors import InvalidShippingSetupError
from order_fulfillment.domain.shipping.network import Lane, Route, cheapest_route, require_code, require_name
from order_fulfillment.domain.shipping.parcel import PackedUnit, ParcelWeight, Tariff, weigh


@dataclass(frozen=True, slots=True)
class DeliveryZone:
    """An area customers order to. Parcels reach it through ``hub_code`` and need ``delivery_days`` from there."""

    code: str
    name: str
    hub_code: str
    delivery_days: int

    def __post_init__(self) -> None:
        require_code(self.code, "zone")
        require_name(self.name, "zone")
        if type(self.delivery_days) is not int or self.delivery_days < 1:
            raise InvalidShippingSetupError(f"delivery days must be a positive integer, got {self.delivery_days!r}")


@dataclass(frozen=True, slots=True)
class DispatchPoint:
    """Where a warehouse hands its parcels to the carrier: the hub, and the local time of the daily collection.

    ``cutoff`` is a wall-clock time in ``time_zone``, the warehouse's own time zone.
    """

    warehouse_code: str
    hub_code: str
    time_zone: str
    cutoff: time

    def __post_init__(self) -> None:
        try:
            ZoneInfo(self.time_zone)
        except (ZoneInfoNotFoundError, ValueError) as error:
            raise InvalidShippingSetupError(f"unknown time zone: {self.time_zone!r}") from error
        if self.cutoff.tzinfo is not None:
            raise InvalidShippingSetupError("the cutoff is a local wall-clock time and must not carry a time zone")

    @property
    def zone_info(self) -> ZoneInfo:
        return ZoneInfo(self.time_zone)


@dataclass(frozen=True, slots=True)
class ShippingSetup:
    """Everything needed to price and schedule a parcel."""

    lanes: Sequence[Lane]
    tariff: Tariff
    calendar: BusinessCalendar


@dataclass(frozen=True, slots=True)
class ParcelPlan:
    """How a parcel from one warehouse would travel to a delivery zone, what it costs and when it arrives.

    ``cost`` is the carrier's price: the tariff for the chargeable weight plus the cost of every lane on the route.
    Dates are local to the warehouse and count business days only.
    """

    warehouse_code: str
    zone_code: str
    items: tuple[tuple[str, int], ...]
    weight: ParcelWeight
    route: Route
    cost: Money
    dispatch_date: date
    delivery_date: date


def plan_parcel(
    items: Mapping[str, int],
    units: Mapping[str, PackedUnit],
    origin: DispatchPoint,
    zone: DeliveryZone,
    setup: ShippingSetup,
    now: datetime,
) -> ParcelPlan:
    """Plans one parcel with the given quantities per SKU, handed over at ``now``.

    The parcel leaves on the dispatch date, travels the cheapest route to the zone's hub and is delivered
    ``delivery_days`` after its arrival there.
    """
    weight = weigh(items, units)
    route = cheapest_route(setup.lanes, origin.hub_code, zone.hub_code, setup.tariff.currency)
    cost = setup.tariff.price_for(weight.chargeable_grams) + route.cost
    dispatch_date = setup.calendar.dispatch_date(now, origin.zone_info, origin.cutoff)
    delivery_date = setup.calendar.add_business_days(dispatch_date, route.transit_days + zone.delivery_days)
    return ParcelPlan(
        warehouse_code=origin.warehouse_code,
        zone_code=zone.code,
        items=tuple(sorted(items.items())),
        weight=weight,
        route=route,
        cost=cost,
        dispatch_date=dispatch_date,
        delivery_date=delivery_date,
    )
