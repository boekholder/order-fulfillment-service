from datetime import UTC, date, datetime, timedelta

import pytest

from order_fulfillment.domain.common import Money
from order_fulfillment.domain.shipping import (
    InvalidShipmentStateError,
    ParcelPlan,
    ParcelWeight,
    Route,
    Shipment,
    ShipmentLine,
    ShipmentStatus,
)
from order_fulfillment.domain.shipping import events as shipping_events

NOW = datetime(2026, 3, 2, 9, 30, tzinfo=UTC)
ARRIVED = NOW + timedelta(days=4, hours=2)
PLAN = ParcelPlan(
    warehouse_code="HAM",
    zone_code="DE-SOUTH",
    items=(("CHAIR-OAK-L", 2), ("LAMP-BRASS", 9)),
    weight=ParcelWeight(22900, 64080),
    route=Route(("H-HAM", "H-FRA", "H-MUC"), Money(630, "EUR"), 2),
    cost=Money(4530, "EUR"),
    dispatch_date=date(2026, 3, 2),
    delivery_date=date(2026, 3, 6),
)


def dispatched() -> Shipment:
    return Shipment.dispatch("shp-000003", "ord-000007", PLAN, NOW)


def test_dispatch_takes_contents_route_cost_and_dates_from_the_plan() -> None:
    assert dispatched() == Shipment(
        id="shp-000003",
        order_id="ord-000007",
        warehouse_code="HAM",
        zone_code="DE-SOUTH",
        status=ShipmentStatus.IN_TRANSIT,
        lines=(ShipmentLine("CHAIR-OAK-L", 2), ShipmentLine("LAMP-BRASS", 9)),
        weight=ParcelWeight(22900, 64080),
        route=("H-HAM", "H-FRA", "H-MUC"),
        cost=Money(4530, "EUR"),
        dispatched_at=NOW,
        dispatch_date=date(2026, 3, 2),
        promised_date=date(2026, 3, 6),
        delivered_at=None,
    )
    assert dispatched().items == {"CHAIR-OAK-L": 2, "LAMP-BRASS": 9}


def test_deliver_marks_parcel_delivered_at_the_given_time_and_keeps_the_rest() -> None:
    shipment = dispatched()

    delivered = shipment.deliver(ARRIVED)

    assert (delivered.status, delivered.delivered_at) == (ShipmentStatus.DELIVERED, ARRIVED)
    assert (delivered.lines, delivered.cost, delivered.promised_date) == (
        shipment.lines,
        shipment.cost,
        shipment.promised_date,
    )
    assert shipment.status is ShipmentStatus.IN_TRANSIT


def test_deliver_is_rejected_when_parcel_was_delivered_already() -> None:
    delivered = dispatched().deliver(ARRIVED)

    with pytest.raises(InvalidShipmentStateError) as raised:
        delivered.deliver(ARRIVED + timedelta(hours=1))

    assert (raised.value.shipment_id, raised.value.status, raised.value.action) == (
        "shp-000003",
        "DELIVERED",
        "deliver",
    )


def test_shipment_dispatched_describes_contents_route_weight_cost_and_dates() -> None:
    event = shipping_events.shipment_dispatched(dispatched())

    assert (event.event_type, event.aggregate_id, event.occurred_at) == (
        "shipping.shipment_dispatched",
        "shp-000003",
        NOW,
    )
    assert event.payload == {
        "shipment_id": "shp-000003",
        "order_id": "ord-000007",
        "warehouse_code": "HAM",
        "zone_code": "DE-SOUTH",
        "promised_date": "2026-03-06",
        "lines": [{"sku": "CHAIR-OAK-L", "quantity": 2}, {"sku": "LAMP-BRASS", "quantity": 9}],
        "route": ["H-HAM", "H-FRA", "H-MUC"],
        "chargeable_grams": 64080,
        "currency": "EUR",
        "cost_cents": 4530,
        "dispatch_date": "2026-03-02",
    }


def test_shipment_delivered_happens_at_delivery_and_names_the_promised_date() -> None:
    event = shipping_events.shipment_delivered(dispatched().deliver(ARRIVED))

    assert (event.event_type, event.aggregate_id, event.occurred_at) == (
        "shipping.shipment_delivered",
        "shp-000003",
        ARRIVED,
    )
    assert event.payload == {
        "shipment_id": "shp-000003",
        "order_id": "ord-000007",
        "warehouse_code": "HAM",
        "zone_code": "DE-SOUTH",
        "promised_date": "2026-03-06",
    }
