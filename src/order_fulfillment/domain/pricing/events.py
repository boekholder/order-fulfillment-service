from __future__ import annotations

from datetime import datetime

from order_fulfillment.domain.common.events import DomainEvent
from order_fulfillment.domain.common.money import Money

PRICE_CHANGED = "pricing.price_changed"


def price_changed(
    price_list_code: str, sku: str, unit_price: Money, previous: Money | None, occurred_at: datetime
) -> DomainEvent:
    """A list price was set; ``previous`` is ``None`` when the list had no price for the item before."""
    return DomainEvent(
        event_type=PRICE_CHANGED,
        aggregate_id=f"{price_list_code}/{sku}",
        occurred_at=occurred_at,
        payload={
            "price_list_code": price_list_code,
            "sku": sku,
            "currency": unit_price.currency,
            "unit_price_cents": unit_price.cents,
            "previous_unit_price_cents": None if previous is None else previous.cents,
        },
    )
