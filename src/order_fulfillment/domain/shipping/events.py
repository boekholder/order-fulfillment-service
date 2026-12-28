from __future__ import annotations

from order_fulfillment.domain.common.events import DomainEvent, JsonValue
from order_fulfillment.domain.shipping.model import Shipment

SHIPMENT_DISPATCHED = "shipping.shipment_dispatched"
SHIPMENT_DELIVERED = "shipping.shipment_delivered"


def shipment_dispatched(shipment: Shipment) -> DomainEvent:
    payload = _shipment_payload(shipment)
    lines: list[JsonValue] = [{"sku": line.sku, "quantity": line.quantity} for line in shipment.lines]
    route: list[JsonValue] = list(shipment.route)
    payload.update(
        {
            "lines": lines,
            "route": route,
            "chargeable_grams": shipment.weight.chargeable_grams,
            "currency": shipment.cost.currency,
            "cost_cents": shipment.cost.cents,
            "dispatch_date": shipment.dispatch_date.isoformat(),
        }
    )
    return DomainEvent(SHIPMENT_DISPATCHED, shipment.id, shipment.dispatched_at, payload)


def shipment_delivered(shipment: Shipment) -> DomainEvent:
    assert shipment.delivered_at is not None
    return DomainEvent(SHIPMENT_DELIVERED, shipment.id, shipment.delivered_at, _shipment_payload(shipment))


def _shipment_payload(shipment: Shipment) -> dict[str, JsonValue]:
    return {
        "shipment_id": shipment.id,
        "order_id": shipment.order_id,
        "warehouse_code": shipment.warehouse_code,
        "zone_code": shipment.zone_code,
        "promised_date": shipment.promised_date.isoformat(),
    }
