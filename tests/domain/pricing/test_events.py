from datetime import UTC, datetime

from order_fulfillment.domain.common import Money
from order_fulfillment.domain.pricing import events as pricing_events

NOW = datetime(2026, 3, 2, 9, 30, tzinfo=UTC)


def test_price_changed_carries_list_sku_currency_and_both_amounts() -> None:
    event = pricing_events.price_changed("SPRING", "CHAIR-OAK-L", Money(4490, "EUR"), Money(4990, "EUR"), NOW)

    assert event.event_type == "pricing.price_changed" == pricing_events.PRICE_CHANGED
    assert event.aggregate_id == "SPRING/CHAIR-OAK-L"
    assert event.occurred_at == NOW
    assert event.payload == {
        "price_list_code": "SPRING",
        "sku": "CHAIR-OAK-L",
        "currency": "EUR",
        "unit_price_cents": 4490,
        "previous_unit_price_cents": 4990,
    }


def test_price_changed_has_no_previous_amount_when_item_was_not_priced_in_list_before() -> None:
    event = pricing_events.price_changed("BASE", "LAMP-BRASS", Money(1290, "EUR"), None, NOW)

    assert event.payload["previous_unit_price_cents"] is None
    assert event.payload["unit_price_cents"] == 1290
