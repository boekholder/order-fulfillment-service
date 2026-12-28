from __future__ import annotations

from datetime import datetime

from order_fulfillment.domain.common.events import DomainEvent, JsonValue
from order_fulfillment.domain.inventory.model import Reservation, StockLevel

STOCK_RECEIVED = "inventory.stock_received"
STOCK_RESERVED = "inventory.stock_reserved"
RESERVATION_CONFIRMED = "inventory.reservation_confirmed"
RESERVATION_RELEASED = "inventory.reservation_released"
RESERVATION_EXPIRED = "inventory.reservation_expired"
RESERVATION_FULFILLED = "inventory.reservation_fulfilled"


def stock_received(level: StockLevel, quantity: int, occurred_at: datetime) -> DomainEvent:
    return DomainEvent(
        event_type=STOCK_RECEIVED,
        aggregate_id=f"{level.warehouse_code}/{level.sku}",
        occurred_at=occurred_at,
        payload={
            "warehouse_code": level.warehouse_code,
            "sku": level.sku,
            "quantity": quantity,
            "on_hand": level.on_hand,
        },
    )


def stock_reserved(reservation: Reservation) -> DomainEvent:
    payload = _reservation_payload(reservation)
    payload["expires_at"] = reservation.expires_at.isoformat()
    return DomainEvent(STOCK_RESERVED, reservation.id, reservation.created_at, payload)


def reservation_confirmed(reservation: Reservation, occurred_at: datetime) -> DomainEvent:
    return DomainEvent(RESERVATION_CONFIRMED, reservation.id, occurred_at, _reservation_payload(reservation))


def reservation_released(reservation: Reservation, occurred_at: datetime) -> DomainEvent:
    return DomainEvent(RESERVATION_RELEASED, reservation.id, occurred_at, _reservation_payload(reservation))


def reservation_expired(reservation: Reservation, occurred_at: datetime) -> DomainEvent:
    return DomainEvent(RESERVATION_EXPIRED, reservation.id, occurred_at, _reservation_payload(reservation))


def reservation_fulfilled(reservation: Reservation, occurred_at: datetime) -> DomainEvent:
    return DomainEvent(RESERVATION_FULFILLED, reservation.id, occurred_at, _reservation_payload(reservation))


def _reservation_payload(reservation: Reservation) -> dict[str, JsonValue]:
    lines: list[JsonValue] = [
        {"sku": line.sku, "warehouse_code": line.warehouse_code, "quantity": line.quantity}
        for line in reservation.lines
    ]
    return {"reservation_id": reservation.id, "order_ref": reservation.order_ref, "lines": lines}
