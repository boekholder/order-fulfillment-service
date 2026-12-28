from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date, datetime
from enum import StrEnum

from order_fulfillment.domain.common.money import Money
from order_fulfillment.domain.shipping.errors import InvalidShipmentStateError
from order_fulfillment.domain.shipping.parcel import ParcelWeight
from order_fulfillment.domain.shipping.planning import ParcelPlan


class ShipmentStatus(StrEnum):
    IN_TRANSIT = "IN_TRANSIT"
    DELIVERED = "DELIVERED"


@dataclass(frozen=True, slots=True)
class ShipmentLine:
    sku: str
    quantity: int


@dataclass(frozen=True, slots=True)
class Shipment:
    """A parcel that left one warehouse for one order.

    An order gets one shipment per warehouse its stock was reserved in. ``promised_date`` is the delivery date that
    was planned when the parcel left; ``delivered_at`` is set exactly when the parcel has been delivered.
    """

    id: str
    order_id: str
    warehouse_code: str
    zone_code: str
    status: ShipmentStatus
    lines: tuple[ShipmentLine, ...]
    weight: ParcelWeight
    route: tuple[str, ...]
    cost: Money
    dispatched_at: datetime
    dispatch_date: date
    promised_date: date
    delivered_at: datetime | None = None

    @classmethod
    def dispatch(cls, shipment_id: str, order_id: str, plan: ParcelPlan, now: datetime) -> Shipment:
        return cls(
            id=shipment_id,
            order_id=order_id,
            warehouse_code=plan.warehouse_code,
            zone_code=plan.zone_code,
            status=ShipmentStatus.IN_TRANSIT,
            lines=tuple(ShipmentLine(sku, quantity) for sku, quantity in plan.items),
            weight=plan.weight,
            route=plan.route.hubs,
            cost=plan.cost,
            dispatched_at=now,
            dispatch_date=plan.dispatch_date,
            promised_date=plan.delivery_date,
        )

    @property
    def items(self) -> dict[str, int]:
        return {line.sku: line.quantity for line in self.lines}

    def deliver(self, now: datetime) -> Shipment:
        if self.status is not ShipmentStatus.IN_TRANSIT:
            raise InvalidShipmentStateError(self.id, self.status.value, "deliver")
        return replace(self, status=ShipmentStatus.DELIVERED, delivered_at=now)
