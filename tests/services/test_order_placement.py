import sqlite3

import pytest

from order_fulfillment.domain.catalog import InvalidItemRequestError, ItemNotSellableError, UnknownItemError
from order_fulfillment.domain.common import FixedClock
from order_fulfillment.domain.inventory import (
    InsufficientStockError,
    ReservationLine,
    ReservationStatus,
    StockLevel,
)
from order_fulfillment.domain.orders import InvalidOrderRequestError, LinePart, OrderLine, OrderStatus
from order_fulfillment.domain.pricing import DiscountScope, MissingExchangeRateError, UnknownCouponError
from order_fulfillment.domain.shipping import UnknownZoneError
from tests.conftest import START
from tests.services.catalog_support import parts
from tests.services.inventory_support import TTL, level, outbox_events, outbox_types
from tests.services.orders_support import RepeatingIdGenerator, count_rows, order_shop
from tests.services.pricing_support import discount, eur


class TestPlaceOrder:
    def test_place_order_freezes_quoted_prices_and_tax_into_a_placed_order(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        shop = order_shop(connection, clock)

        order = shop.orders.place_order([("CHAIR-OAK-L", 3), ("LAMP-BRASS", 2)], "EUR", "DE-EAST")

        assert order.lines == (
            OrderLine(1, "CHAIR-OAK-L", 3, eur(4990), eur(0), eur(0), 1900, eur(2844), (LinePart("CHAIR-OAK-L", 3),)),
            OrderLine(2, "LAMP-BRASS", 2, eur(1290), eur(0), eur(0), 700, eur(181), (LinePart("LAMP-BRASS", 2),)),
        )
        assert (order.id, order.status, order.currency, order.coupon_code, order.reservation_id) == (
            "ord-000001",
            OrderStatus.PLACED,
            "EUR",
            None,
            "res-000001",
        )
        assert (order.placed_at, order.updated_at, order.version) == (START, START, 1)
        assert (order.net_total, order.tax_total, order.gross_total) == (eur(17550), eur(3025), eur(20575))
        assert shop.orders.get_order("ord-000001") == order

    def test_place_order_reserves_the_items_under_the_order_id(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        shop = order_shop(connection, clock)

        order = shop.orders.place_order([("CHAIR-OAK-L", 3), ("LAMP-BRASS", 2)], "EUR", "DE-EAST")

        reservation = shop.inventory.get_reservation(order.reservation_id)
        assert (reservation.order_ref, reservation.status, reservation.expires_at) == (
            "ord-000001",
            ReservationStatus.ACTIVE,
            START + TTL,
        )
        assert reservation.lines == (ReservationLine("CHAIR-OAK-L", "BER", 3), ReservationLine("LAMP-BRASS", "BER", 2))
        assert level(shop.inventory, "BER", "CHAIR-OAK-L") == StockLevel("BER", "CHAIR-OAK-L", on_hand=5, reserved=3)
        assert level(shop.inventory, "BER", "LAMP-BRASS") == StockLevel("BER", "LAMP-BRASS", on_hand=4, reserved=2)

    def test_place_order_reserves_the_variants_inside_bundles_but_keeps_bundle_as_order_line(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        shop = order_shop(connection, clock)

        order = shop.orders.place_order([("SET-PAIR", 2), ("LAMP-BRASS", 1)], "EUR", "DE-EAST")

        assert [(line.sku, line.quantity, line.unit_price, line.tax_rate_bp) for line in order.lines] == [
            ("SET-PAIR", 2, eur(11270), 1900),
            ("LAMP-BRASS", 1, eur(1290), 700),
        ]
        reservation = shop.inventory.get_reservation(order.reservation_id)
        assert reservation.lines == (ReservationLine("CHAIR-OAK-L", "BER", 4), ReservationLine("LAMP-BRASS", "BER", 3))

    def test_place_order_writes_reserved_and_placed_events_in_that_order(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        shop = order_shop(connection, clock)
        before = len(outbox_types(connection))

        shop.orders.place_order([("CHAIR-OAK-L", 3), ("LAMP-BRASS", 2)], "EUR", "DE-EAST")

        assert outbox_types(connection)[before:] == ["inventory.stock_reserved", "orders.order_placed"]
        placed = outbox_events(connection)[-1]
        assert (placed.aggregate_id, placed.occurred_at) == ("ord-000001", START)
        assert placed.payload == {
            "order_id": "ord-000001",
            "reservation_id": "res-000001",
            "destination": "DE-EAST",
            "currency": "EUR",
            "coupon_code": None,
            "net_cents": 17550,
            "tax_cents": 3025,
            "gross_cents": 20575,
            "lines": [
                {"sku": "CHAIR-OAK-L", "quantity": 3, "unit_price_cents": 4990, "net_cents": 14970, "tax_cents": 2844},
                {"sku": "LAMP-BRASS", "quantity": 2, "unit_price_cents": 1290, "net_cents": 2580, "tax_cents": 181},
            ],
        }

    def test_place_order_applies_coupon_and_stores_its_code(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        shop = order_shop(connection, clock)
        shop.pricing.define_discount(discount("SPRING", DiscountScope.ORDER, percent_bp=1000, coupon_code="SPRING"))

        order = shop.orders.place_order([("CHAIR-OAK-L", 3), ("LAMP-BRASS", 2)], "EUR", "DE-EAST", coupon_code="SPRING")

        assert order.coupon_code == "SPRING"
        assert [(line.order_discount, line.tax) for line in order.lines] == [
            (eur(1497), eur(2560)),
            (eur(258), eur(163)),
        ]
        assert order.gross_total == eur(18518)
        assert shop.orders.get_order(order.id) == order

    def test_place_order_rounds_line_tax_of_half_a_cent_up(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        shop = order_shop(connection, clock)

        order = shop.orders.place_order([("CHAIR-OAK-L", 5)], "EUR", "DE-EAST")

        assert (order.lines[0].tax, order.net_total, order.tax_total, order.gross_total) == (
            eur(4741),
            eur(24950),
            eur(4741),
            eur(29691),
        )

    def test_place_order_keeps_agreed_prices_when_list_price_changes_afterwards(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        shop = order_shop(connection, clock)
        order = shop.orders.place_order([("CHAIR-OAK-L", 3)], "EUR", "DE-EAST")

        shop.pricing.set_price("BASE", "CHAIR-OAK-L", eur(5490))

        stored = shop.orders.get_order(order.id)
        assert (stored.lines[0].unit_price, stored.gross_total) == (eur(4990), eur(17814))

    def test_place_order_succeeds_when_combined_stock_is_exactly_sufficient(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        shop = order_shop(connection, clock)

        order = shop.orders.place_order([("CHAIR-OAK-L", 13)], "EUR", "DE-EAST")

        reservation = shop.inventory.get_reservation(order.reservation_id)
        assert reservation.lines == (ReservationLine("CHAIR-OAK-L", "BER", 5), ReservationLine("CHAIR-OAK-L", "HAM", 8))

    def test_place_order_raises_insufficient_stock_and_records_nothing_when_one_unit_is_missing(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        shop = order_shop(connection, clock)
        events_before = outbox_types(connection)

        with pytest.raises(InsufficientStockError) as raised:
            shop.orders.place_order([("LAMP-BRASS", 2), ("CHAIR-OAK-L", 14)], "EUR", "DE-EAST")

        assert (raised.value.sku, raised.value.requested, raised.value.available) == ("CHAIR-OAK-L", 14, 13)
        assert shop.orders.list_orders() == []
        assert count_rows(connection, "reservations") == 0
        assert level(shop.inventory, "BER", "LAMP-BRASS") == StockLevel("BER", "LAMP-BRASS", on_hand=4, reserved=0)
        assert outbox_types(connection) == events_before

    def test_place_order_frees_stock_of_due_reservations_before_reserving(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        shop = order_shop(connection, clock)
        first = shop.orders.place_order([("CHAIR-OAK-L", 13)], "EUR", "DE-EAST")
        clock.advance(TTL)

        second = shop.orders.place_order([("CHAIR-OAK-L", 5)], "EUR", "DE-EAST")

        assert shop.inventory.get_reservation(first.reservation_id).status is ReservationStatus.EXPIRED
        assert shop.inventory.get_reservation(second.reservation_id).lines == (
            ReservationLine("CHAIR-OAK-L", "BER", 5),
        )

    def test_place_order_leaves_no_reservation_behind_when_storing_the_order_fails(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        shop = order_shop(connection, clock, order_ids=RepeatingIdGenerator("ord-000777"))
        original = shop.orders.place_order([("CHAIR-OAK-L", 2)], "EUR", "DE-EAST")
        cancelled = shop.orders.cancel_order(original.id)
        events_before = outbox_types(connection)

        with pytest.raises(sqlite3.IntegrityError):
            shop.orders.place_order([("LAMP-BRASS", 3)], "EUR", "DE-EAST")

        assert count_rows(connection, "reservations") == 1
        assert level(shop.inventory, "BER", "LAMP-BRASS") == StockLevel("BER", "LAMP-BRASS", on_hand=4, reserved=0)
        assert outbox_types(connection) == events_before
        assert shop.orders.get_order("ord-000777") == cancelled

    def test_place_order_raises_invalid_request_when_no_items_are_given(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        with pytest.raises(InvalidOrderRequestError):
            order_shop(connection, clock).orders.place_order([], "EUR", "DE-EAST")

    def test_place_order_raises_invalid_item_request_when_sku_appears_twice(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        shop = order_shop(connection, clock)

        with pytest.raises(InvalidItemRequestError):
            shop.orders.place_order([("LAMP-BRASS", 1), ("LAMP-BRASS", 2)], "EUR", "DE-EAST")

        assert count_rows(connection, "reservations") == 0

    def test_place_order_raises_unknown_item_and_reserves_nothing_when_sku_does_not_exist(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        shop = order_shop(connection, clock)

        with pytest.raises(UnknownItemError):
            shop.orders.place_order([("LAMP-BRASS", 1), ("SOFA-RED", 1)], "EUR", "DE-EAST")

        assert count_rows(connection, "reservations") == 0
        assert shop.orders.list_orders() == []

    def test_place_order_raises_unknown_zone_and_reserves_nothing_when_destination_does_not_exist(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        shop = order_shop(connection, clock)
        events = outbox_types(connection)

        with pytest.raises(UnknownZoneError) as raised:
            shop.orders.place_order([("LAMP-BRASS", 1)], "EUR", "AT-VIE")

        assert raised.value.zone_code == "AT-VIE"
        assert count_rows(connection, "reservations") == 0
        assert level(shop.inventory, "BER", "LAMP-BRASS") == StockLevel("BER", "LAMP-BRASS", on_hand=4, reserved=0)
        assert shop.orders.list_orders() == []
        assert outbox_types(connection) == events

    def test_place_order_stores_destination_and_freezes_bundle_contents_as_line_parts(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        shop = order_shop(connection, clock)

        order = shop.orders.place_order([("SET-ROOM", 1), ("LAMP-BRASS", 2)], "EUR", "DE-SOUTH")
        shop.catalog.change_bundle_components("SET-PAIR", parts(CHAIR_OAK_L=1))

        stored = shop.orders.get_order(order.id)
        assert stored.destination == "DE-SOUTH"
        assert [line.parts for line in stored.lines] == [
            (LinePart("CHAIR-ASH-M", 4), LinePart("CHAIR-OAK-L", 6), LinePart("LAMP-BRASS", 3)),
            (LinePart("LAMP-BRASS", 2),),
        ]

    def test_place_order_raises_not_sellable_when_bundle_contains_discontinued_variant(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        shop = order_shop(connection, clock)
        shop.catalog.discontinue("LAMP-BRASS")

        with pytest.raises(ItemNotSellableError):
            shop.orders.place_order([("SET-PAIR", 1)], "EUR", "DE-EAST")

        assert count_rows(connection, "orders") == 0

    def test_place_order_raises_missing_exchange_rate_and_reserves_nothing_when_currency_has_no_rate(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        shop = order_shop(connection, clock)

        with pytest.raises(MissingExchangeRateError):
            shop.orders.place_order([("CHAIR-OAK-L", 1)], "GBP", "DE-EAST")

        assert count_rows(connection, "reservations") == 0

    def test_place_order_raises_unknown_coupon_and_reserves_nothing_when_coupon_does_not_exist(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        shop = order_shop(connection, clock)

        with pytest.raises(UnknownCouponError):
            shop.orders.place_order([("CHAIR-OAK-L", 1)], "EUR", "DE-EAST", coupon_code="NOPE")

        assert count_rows(connection, "reservations") == 0
