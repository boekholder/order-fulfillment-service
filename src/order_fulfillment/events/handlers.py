from __future__ import annotations

from order_fulfillment.domain.catalog import events as catalog_events
from order_fulfillment.domain.common import DomainEvent
from order_fulfillment.domain.inventory import events as inventory_events
from order_fulfillment.domain.orders import events as order_events
from order_fulfillment.domain.pricing import events as pricing_events
from order_fulfillment.events.dispatcher import Subscription
from order_fulfillment.services.orders import OrderService
from order_fulfillment.services.payments import PaymentService
from order_fulfillment.services.pricing import PricingService


def subscriptions(pricing: PricingService, orders: OrderService, payments: PaymentService) -> list[Subscription]:
    """Who reacts to which event, in the order the reactions run."""

    def cancel_unpaid_order(event: DomainEvent) -> None:
        orders.cancel_for_expired_reservation(_text(event, "order_ref"))

    def refund_cancelled_order(event: DomainEvent) -> None:
        payments.refund_cancelled_order(_text(event, "order_id"))

    return [
        Subscription(catalog_events.BUNDLE_CHANGED, "pricing.forget_cached_components", pricing.handle_event),
        Subscription(pricing_events.PRICE_CHANGED, "pricing.forget_cached_prices", pricing.handle_event),
        Subscription(inventory_events.RESERVATION_EXPIRED, "orders.cancel_unpaid_order", cancel_unpaid_order),
        Subscription(order_events.ORDER_CANCELLED, "payments.refund_cancelled_order", refund_cancelled_order),
    ]


def _text(event: DomainEvent, key: str) -> str:
    value = event.payload[key]
    assert isinstance(value, str)
    return value
