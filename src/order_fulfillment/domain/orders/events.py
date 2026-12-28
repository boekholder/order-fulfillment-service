from __future__ import annotations

from order_fulfillment.domain.common.events import DomainEvent, JsonValue
from order_fulfillment.domain.orders.model import Order, OrderAction

ORDER_PLACED = "orders.order_placed"
ORDER_PAID = "orders.order_paid"
ORDER_PARTIALLY_SHIPPED = "orders.order_partially_shipped"
ORDER_SHIPPED = "orders.order_shipped"
ORDER_DELIVERED = "orders.order_delivered"
ORDER_CANCELLED = "orders.order_cancelled"

_EVENT_TYPE_BY_ACTION: dict[OrderAction, str] = {
    OrderAction.PAY: ORDER_PAID,
    OrderAction.SHIP_PARTIALLY: ORDER_PARTIALLY_SHIPPED,
    OrderAction.SHIP: ORDER_SHIPPED,
    OrderAction.DELIVER: ORDER_DELIVERED,
    OrderAction.CANCEL: ORDER_CANCELLED,
}


def order_placed(order: Order) -> DomainEvent:
    lines: list[JsonValue] = [
        {
            "sku": line.sku,
            "quantity": line.quantity,
            "unit_price_cents": line.unit_price.cents,
            "net_cents": line.net.cents,
            "tax_cents": line.tax.cents,
        }
        for line in order.lines
    ]
    return DomainEvent(
        event_type=ORDER_PLACED,
        aggregate_id=order.id,
        occurred_at=order.placed_at,
        payload={
            "order_id": order.id,
            "reservation_id": order.reservation_id,
            "destination": order.destination,
            "currency": order.currency,
            "coupon_code": order.coupon_code,
            "net_cents": order.net_total.cents,
            "tax_cents": order.tax_total.cents,
            "gross_cents": order.gross_total.cents,
            "lines": lines,
        },
    )


def order_transitioned(previous: Order, current: Order, action: OrderAction) -> DomainEvent:
    """Describes the step from ``previous`` to ``current``; the event type names the action."""
    payload: dict[str, JsonValue] = {
        "order_id": current.id,
        "from_status": previous.status.value,
        "to_status": current.status.value,
        "currency": current.currency,
        "gross_cents": current.gross_total.cents,
    }
    if current.cancellation_reason is not None:
        payload["reason"] = current.cancellation_reason.value
    return DomainEvent(_EVENT_TYPE_BY_ACTION[action], current.id, current.updated_at, payload)
