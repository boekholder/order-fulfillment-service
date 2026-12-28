from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime

from order_fulfillment.domain.common.events import DomainEvent, JsonValue
from order_fulfillment.domain.inventory.model import Reservation, ReservationLine, StockLevel

STOCK_RECEIVED = "inventory.stock_received"
STOCK_RESERVED = "inventory.stock_reserved"
RESERVATION_CONFIRMED = "inventory.reservation_confirmed"
RESERVATION_RELEASED = "inventory.reservation_released"
RESERVATION_EXPIRED = "inventory.reservation_expired"
RESERVATION_PARTIALLY_FULFILLED = "inventory.reservation_partially_fulfilled"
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
    payload = _reservation_payload(reservation, reservation.lines)
    payload["expires_at"] = reservation.expires_at.isoformat()
    return DomainEvent(STOCK_RESERVED, reservation.id, reservation.created_at, payload)


def reservation_confirmed(reservation: Reservation, occurred_at: datetime) -> DomainEvent:
    payload = _reservation_payload(reservation, reservation.lines)
    return DomainEvent(RESERVATION_CONFIRMED, reservation.id, occurred_at, payload)


def reservation_released(reservation: Reservation, occurred_at: datetime) -> DomainEvent:
    """Lists the lines that were given back, i.e. those that had not left their warehouse."""
    payload = _reservation_payload(reservation, reservation.open_lines)
    return DomainEvent(RESERVATION_RELEASED, reservation.id, occurred_at, payload)


def reservation_expired(reservation: Reservation, occurred_at: datetime) -> DomainEvent:
    """Lists the lines that were given back, i.e. those that had not left their warehouse."""
    payload = _reservation_payload(reservation, reservation.open_lines)
    return DomainEvent(RESERVATION_EXPIRED, reservation.id, occurred_at, payload)


def reservation_fulfilled(
    reservation: Reservation, lines: Sequence[ReservationLine], occurred_at: datetime
) -> DomainEvent:
    """``lines`` are the lines that left their warehouse with this step.

    The event is partial while other lines are still open and final once the whole reservation is fulfilled.
    """
    event_type = RESERVATION_FULFILLED if not reservation.open_lines else RESERVATION_PARTIALLY_FULFILLED
    return DomainEvent(event_type, reservation.id, occurred_at, _reservation_payload(reservation, lines))


def _reservation_payload(reservation: Reservation, lines_to_list: Sequence[ReservationLine]) -> dict[str, JsonValue]:
    lines: list[JsonValue] = [
        {"sku": line.sku, "warehouse_code": line.warehouse_code, "quantity": line.quantity} for line in lines_to_list
    ]
    return {"reservation_id": reservation.id, "order_ref": reservation.order_ref, "lines": lines}
