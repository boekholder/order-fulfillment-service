import sqlite3
from dataclasses import replace
from datetime import date, timedelta

import pytest

from order_fulfillment.domain.common import FixedClock
from order_fulfillment.domain.inventory import ReservationLine, ReservationStatus, StockLevel
from order_fulfillment.domain.orders import InvalidOrderTransitionError, LinePart, OrderNotFoundError, OrderStatus
from order_fulfillment.domain.shipping import (
    InvalidShipmentStateError,
    NothingToShipError,
    ParcelTooHeavyError,
    ParcelWeight,
    Shipment,
    ShipmentLine,
    ShipmentNotFoundError,
    ShipmentStatus,
)
from tests.services.inventory_support import level, outbox_events, outbox_types
from tests.services.orders_support import count_rows
from tests.services.shipments_support import BER_PLAN, HAM_PLAN, SHIP_AT, ShipmentShop, shipment_shop
from tests.services.shipping_support import eur

DELIVERED_AT = SHIP_AT + timedelta(days=3)


def stock_snapshot(shop: ShipmentShop) -> list[StockLevel]:
    return [lv for sku in ("CHAIR-OAK-L", "LAMP-BRASS") for lv in shop.inventory.stock_levels(sku)]


class TestPlanOrder:
    def test_plan_order_plans_one_parcel_per_warehouse_in_code_order(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        shop = shipment_shop(connection, clock)

        assert shop.shipments.plan_order("ord-000001") == [BER_PLAN, HAM_PLAN]

    def test_plan_order_plans_parcels_for_an_order_that_is_not_paid_yet(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        shop = shipment_shop(connection, clock, paid=False)

        assert shop.shipments.plan_order("ord-000001") == [BER_PLAN, HAM_PLAN]

    def test_plan_order_leaves_out_warehouses_that_have_shipped(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        shop = shipment_shop(connection, clock)
        shop.shipments.ship("ord-000001", "HAM")

        assert shop.shipments.plan_order("ord-000001") == [BER_PLAN]

    def test_plan_order_is_empty_once_the_order_is_cancelled(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        shop = shipment_shop(connection, clock)
        shop.orders.cancel_order("ord-000001")

        assert shop.shipments.plan_order("ord-000001") == []

    def test_plan_order_moves_dispatch_of_a_warehouse_past_its_own_cutoff_to_the_next_day(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        shop = shipment_shop(connection, clock)
        clock.set(SHIP_AT.replace(hour=13, minute=0))

        ber, ham = shop.shipments.plan_order("ord-000001")

        assert (ber.dispatch_date, ber.delivery_date) == (date(2026, 3, 2), date(2026, 3, 6))
        assert (ham.dispatch_date, ham.delivery_date) == (date(2026, 3, 3), date(2026, 3, 9))

    def test_plan_order_raises_not_found_when_order_is_unknown(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        with pytest.raises(OrderNotFoundError):
            shipment_shop(connection, clock).shipments.plan_order("ord-000009")


class TestShip:
    def test_ship_dispatches_the_warehouses_reserved_units_as_one_planned_parcel(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        shop = shipment_shop(connection, clock)

        shipment = shop.shipments.ship("ord-000001", "HAM")

        assert shipment == Shipment.dispatch("shp-000001", "ord-000001", HAM_PLAN, SHIP_AT)
        assert shipment.lines == (ShipmentLine("CHAIR-OAK-L", 2), ShipmentLine("LAMP-BRASS", 9))
        assert shop.shipments.get_shipment("shp-000001") == shipment

    def test_ship_records_the_units_on_the_order_lines_and_leaves_order_partially_shipped(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        shop = shipment_shop(connection, clock)

        shop.shipments.ship("ord-000001", "HAM")

        order = shop.orders.get_order("ord-000001")
        assert (order.status, order.version, order.updated_at) == (OrderStatus.PARTIALLY_SHIPPED, 3, SHIP_AT)
        assert [line.parts for line in order.lines] == [
            (LinePart("CHAIR-OAK-L", 2, 2), LinePart("LAMP-BRASS", 1, 1)),
            (LinePart("LAMP-BRASS", 9, 8),),
        ]

    def test_ship_takes_the_units_out_of_the_warehouse_and_fulfills_its_reservation_lines(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        shop = shipment_shop(connection, clock)

        shop.shipments.ship("ord-000001", "HAM")

        assert level(shop.inventory, "HAM", "CHAIR-OAK-L") == StockLevel("HAM", "CHAIR-OAK-L", on_hand=6, reserved=0)
        assert level(shop.inventory, "HAM", "LAMP-BRASS") == StockLevel("HAM", "LAMP-BRASS", on_hand=0, reserved=0)
        assert level(shop.inventory, "BER", "LAMP-BRASS") == StockLevel("BER", "LAMP-BRASS", on_hand=4, reserved=1)
        reservation = shop.inventory.get_reservation("res-000001")
        assert reservation.status is ReservationStatus.CONFIRMED
        assert reservation.open_lines == (ReservationLine("LAMP-BRASS", "BER", 1),)

    def test_ship_writes_order_reservation_and_shipment_events_in_that_order(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        shop = shipment_shop(connection, clock)
        before = len(outbox_types(connection))

        shop.shipments.ship("ord-000001", "HAM")

        events = outbox_events(connection)[before:]
        assert [(e.event_type, e.aggregate_id, e.occurred_at) for e in events] == [
            ("orders.order_partially_shipped", "ord-000001", SHIP_AT),
            ("inventory.reservation_partially_fulfilled", "res-000001", SHIP_AT),
            ("shipping.shipment_dispatched", "shp-000001", SHIP_AT),
        ]
        assert events[0].payload["to_status"] == "PARTIALLY_SHIPPED"
        assert events[2].payload["cost_cents"] == 4530

    def test_ship_of_the_last_warehouse_completes_order_and_reservation(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        shop = shipment_shop(connection, clock)
        shop.shipments.ship("ord-000001", "HAM")
        before = len(outbox_types(connection))

        shipment = shop.shipments.ship("ord-000001", "BER")

        assert (shipment.id, shipment.cost, shipment.weight) == ("shp-000002", eur(1440), ParcelWeight(900, 3280))
        order = shop.orders.get_order("ord-000001")
        assert order.status is OrderStatus.SHIPPED
        assert [line.shipped_units for line in order.lines] == [3, 9]
        assert shop.inventory.get_reservation("res-000001").status is ReservationStatus.FULFILLED
        assert level(shop.inventory, "BER", "LAMP-BRASS") == StockLevel("BER", "LAMP-BRASS", on_hand=3, reserved=0)
        assert outbox_types(connection)[before:] == [
            "orders.order_shipped",
            "inventory.reservation_fulfilled",
            "shipping.shipment_dispatched",
        ]

    def test_ship_raises_nothing_to_ship_and_changes_nothing_when_warehouse_has_shipped_already(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        shop = shipment_shop(connection, clock)
        shop.shipments.ship("ord-000001", "HAM")
        order, stock, events = shop.orders.get_order("ord-000001"), stock_snapshot(shop), outbox_types(connection)

        with pytest.raises(NothingToShipError) as raised:
            shop.shipments.ship("ord-000001", "HAM")

        assert (raised.value.order_id, raised.value.warehouse_code) == ("ord-000001", "HAM")
        assert shop.orders.get_order("ord-000001") == order
        assert stock_snapshot(shop) == stock
        assert outbox_types(connection) == events
        assert count_rows(connection, "shipments") == 1

    def test_ship_raises_nothing_to_ship_when_warehouse_holds_nothing_for_the_order(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        shop = shipment_shop(connection, clock)

        with pytest.raises(NothingToShipError):
            shop.shipments.ship("ord-000001", "MUC")

    def test_ship_raises_nothing_to_ship_when_order_was_cancelled(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        shop = shipment_shop(connection, clock)
        shop.orders.cancel_order("ord-000001")

        with pytest.raises(NothingToShipError):
            shop.shipments.ship("ord-000001", "HAM")

    def test_ship_is_rejected_and_changes_nothing_when_order_is_not_paid(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        shop = shipment_shop(connection, clock, paid=False)
        order, stock, events = shop.orders.get_order("ord-000001"), stock_snapshot(shop), outbox_types(connection)

        with pytest.raises(InvalidOrderTransitionError):
            shop.shipments.ship("ord-000001", "HAM")

        assert shop.orders.get_order("ord-000001") == order
        assert (
            shop.inventory.get_reservation("res-000001").open_lines
            == shop.inventory.get_reservation("res-000001").lines
        )
        assert stock_snapshot(shop) == stock
        assert outbox_types(connection) == events
        assert count_rows(connection, "shipments") == 0

    def test_ship_rolls_back_order_and_stock_when_the_parcel_is_too_heavy(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        shop = shipment_shop(connection, clock)
        heavy = shop.orders.place_order([("CHAIR-OAK-L", 6)], "EUR", "DE-EAST")
        shop.orders.mark_paid(heavy.id)
        order, stock, events = shop.orders.get_order(heavy.id), stock_snapshot(shop), outbox_types(connection)

        with pytest.raises(ParcelTooHeavyError) as raised:
            shop.shipments.ship(heavy.id, "HAM")

        assert raised.value.chargeable_grams == 103680
        assert shop.orders.get_order(heavy.id) == order
        assert stock_snapshot(shop) == stock
        assert outbox_types(connection) == events

    def test_ship_after_the_warehouse_cutoff_promises_delivery_from_the_next_business_day(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        shop = shipment_shop(connection, clock)
        clock.set(SHIP_AT.replace(hour=13, minute=0))

        shipment = shop.shipments.ship("ord-000001", "HAM")

        assert (shipment.dispatch_date, shipment.promised_date) == (date(2026, 3, 3), date(2026, 3, 9))


class TestDeliver:
    def test_deliver_records_the_arrival_and_writes_delivered_event(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        shop = shipment_shop(connection, clock)
        shipped = shop.shipments.ship("ord-000001", "HAM")
        clock.set(DELIVERED_AT)
        before = len(outbox_types(connection))

        delivered = shop.shipments.deliver("shp-000001")

        assert delivered == replace(shipped, status=ShipmentStatus.DELIVERED, delivered_at=DELIVERED_AT)
        assert shop.shipments.get_shipment("shp-000001") == delivered
        assert outbox_types(connection)[before:] == ["shipping.shipment_delivered"]

    def test_deliver_keeps_partially_shipped_order_while_units_are_still_in_the_warehouse(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        shop = shipment_shop(connection, clock)
        shop.shipments.ship("ord-000001", "HAM")
        clock.set(DELIVERED_AT)

        shop.shipments.deliver("shp-000001")

        assert shop.orders.get_order("ord-000001").status is OrderStatus.PARTIALLY_SHIPPED

    def test_deliver_keeps_shipped_order_while_another_parcel_is_still_on_its_way(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        shop = shipment_shop(connection, clock)
        shop.shipments.ship("ord-000001", "HAM")
        shop.shipments.ship("ord-000001", "BER")
        clock.set(DELIVERED_AT)

        shop.shipments.deliver("shp-000002")

        assert shop.orders.get_order("ord-000001").status is OrderStatus.SHIPPED

    def test_deliver_of_the_last_parcel_marks_the_order_delivered(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        shop = shipment_shop(connection, clock)
        shop.shipments.ship("ord-000001", "HAM")
        clock.set(DELIVERED_AT)
        shop.shipments.deliver("shp-000001")
        shop.shipments.ship("ord-000001", "BER")
        clock.advance(timedelta(days=2))
        before = len(outbox_types(connection))

        shop.shipments.deliver("shp-000002")

        order = shop.orders.get_order("ord-000001")
        assert (order.status, order.updated_at) == (OrderStatus.DELIVERED, DELIVERED_AT + timedelta(days=2))
        assert outbox_types(connection)[before:] == ["shipping.shipment_delivered", "orders.order_delivered"]

    def test_deliver_keeps_a_cancelled_order_cancelled(self, connection: sqlite3.Connection, clock: FixedClock) -> None:
        shop = shipment_shop(connection, clock)
        shop.shipments.ship("ord-000001", "HAM")
        shop.orders.cancel_order("ord-000001")
        clock.set(DELIVERED_AT)

        shop.shipments.deliver("shp-000001")

        assert shop.orders.get_order("ord-000001").status is OrderStatus.CANCELLED

    def test_deliver_is_rejected_and_writes_nothing_when_parcel_was_delivered_already(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        shop = shipment_shop(connection, clock)
        shop.shipments.ship("ord-000001", "HAM")
        delivered = shop.shipments.deliver("shp-000001")
        events = outbox_types(connection)

        with pytest.raises(InvalidShipmentStateError):
            shop.shipments.deliver("shp-000001")

        assert shop.shipments.get_shipment("shp-000001") == delivered
        assert outbox_types(connection) == events

    def test_deliver_raises_not_found_when_shipment_is_unknown(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        with pytest.raises(ShipmentNotFoundError) as raised:
            shipment_shop(connection, clock).shipments.deliver("shp-000404")

        assert raised.value.shipment_id == "shp-000404"


class TestCancelPartiallyShippedOrder:
    def test_cancel_gives_back_only_the_stock_that_has_not_been_shipped(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        shop = shipment_shop(connection, clock)
        shop.shipments.ship("ord-000001", "HAM")
        before = len(outbox_types(connection))

        shop.orders.cancel_order("ord-000001")

        assert level(shop.inventory, "BER", "LAMP-BRASS") == StockLevel("BER", "LAMP-BRASS", on_hand=4, reserved=0)
        assert level(shop.inventory, "HAM", "LAMP-BRASS") == StockLevel("HAM", "LAMP-BRASS", on_hand=0, reserved=0)
        assert level(shop.inventory, "HAM", "CHAIR-OAK-L") == StockLevel("HAM", "CHAIR-OAK-L", on_hand=6, reserved=0)
        assert shop.inventory.get_reservation("res-000001").status is ReservationStatus.RELEASED
        events = outbox_events(connection)[before:]
        assert [e.event_type for e in events] == ["inventory.reservation_released", "orders.order_cancelled"]
        assert events[0].payload["lines"] == [{"sku": "LAMP-BRASS", "warehouse_code": "BER", "quantity": 1}]
        assert events[1].payload["from_status"] == "PARTIALLY_SHIPPED"

    def test_cancel_is_rejected_once_every_warehouse_has_shipped(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        shop = shipment_shop(connection, clock)
        shop.shipments.ship("ord-000001", "HAM")
        shop.shipments.ship("ord-000001", "BER")

        with pytest.raises(InvalidOrderTransitionError):
            shop.orders.cancel_order("ord-000001")


class TestShipmentsForOrder:
    def test_shipments_for_order_lists_parcels_in_dispatch_order(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        shop = shipment_shop(connection, clock)
        shop.shipments.ship("ord-000001", "HAM")
        clock.advance(timedelta(minutes=30))
        shop.shipments.ship("ord-000001", "BER")

        assert [(s.id, s.warehouse_code) for s in shop.shipments.shipments_for_order("ord-000001")] == [
            ("shp-000001", "HAM"),
            ("shp-000002", "BER"),
        ]

    def test_shipments_for_order_is_empty_before_anything_shipped(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        assert shipment_shop(connection, clock).shipments.shipments_for_order("ord-000001") == []

    def test_shipments_for_order_raises_not_found_when_order_is_unknown(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        with pytest.raises(OrderNotFoundError):
            shipment_shop(connection, clock).shipments.shipments_for_order("ord-000009")
