import sqlite3
from datetime import date, timedelta

import pytest

from order_fulfillment.domain.common import FixedClock, Money
from order_fulfillment.domain.payments import RefundReason
from order_fulfillment.domain.reporting import Booking, CategoryFigures, CouponSales, Delivery
from order_fulfillment.persistence.reporting import ReportingQueries
from tests.services.reporting_support import ReportingShop, reporting_shop, utc

TICK = timedelta(microseconds=1)
ALL_OF_MARCH = (utc(1, 0), utc(31, 0))


def eur(cents: int) -> Money:
    return Money(cents, "EUR")


@pytest.fixture
def shop(connection: sqlite3.Connection, clock: FixedClock) -> ReportingShop:
    return reporting_shop(connection, clock)


@pytest.fixture
def queries(shop: ReportingShop, connection: sqlite3.Connection) -> ReportingQueries:
    return ReportingQueries(connection)


class TestPayments:
    def test_captured_payments_lists_every_captured_payment_with_its_full_amount_oldest_first(
        self, queries: ReportingQueries
    ) -> None:
        assert queries.captured_payments("EUR", *ALL_OF_MARCH) == [
            Booking(utc(1, 23, 35), eur(20575)),
            Booking(utc(2, 23, 20), eur(3989)),
            Booking(utc(3, 14, 5), eur(33088)),
            Booking(utc(4, 8, 5), eur(11876)),
            Booking(utc(4, 23, 30), eur(4433)),
            Booking(utc(4, 23, 45), eur(2761)),
        ]

    def test_captured_payments_includes_the_window_start_and_excludes_its_end(self, queries: ReportingQueries) -> None:
        paid_at = utc(2, 23, 20)

        assert queries.captured_payments("EUR", paid_at, paid_at + TICK) == [Booking(paid_at, eur(3989))]
        assert queries.captured_payments("EUR", paid_at - TICK, paid_at) == []

    def test_captured_payments_leaves_out_declined_payments(self, queries: ReportingQueries) -> None:
        assert queries.captured_payments("EUR", utc(4, 13), utc(4, 14)) == []

    def test_captured_payments_covers_only_the_requested_currency(self, queries: ReportingQueries) -> None:
        assert queries.captured_payments("USD", *ALL_OF_MARCH) == [Booking(utc(4, 14, 5), Money(1518, "USD"))]

    def test_payment_totals_counts_and_adds_up_the_captured_payments_of_the_window(
        self, queries: ReportingQueries
    ) -> None:
        assert queries.payment_totals("EUR", utc(2, 0), utc(4, 12)) == (3, eur(48953))

    def test_payment_totals_is_zero_for_an_empty_window(self, queries: ReportingQueries) -> None:
        assert queries.payment_totals("EUR", utc(5, 0), utc(6, 0)) == (0, eur(0))


class TestRefunds:
    def test_refunds_are_listed_by_when_they_were_made_not_when_the_payment_was_captured(
        self, queries: ReportingQueries
    ) -> None:
        assert queries.refunds("EUR", utc(4, 0), utc(5, 0)) == [
            Booking(utc(4, 9), eur(11876)),
            Booking(utc(4, 12), eur(1500)),
        ]
        assert queries.refunds("EUR", utc(1, 0), utc(4, 0)) == []

    def test_refunds_include_the_window_start_and_exclude_its_end(self, queries: ReportingQueries) -> None:
        assert queries.refunds("EUR", utc(4, 12), utc(4, 12) + TICK) == [Booking(utc(4, 12), eur(1500))]
        assert queries.refunds("EUR", utc(4, 11), utc(4, 12)) == []

    def test_refunds_cover_only_the_requested_currency(self, queries: ReportingQueries) -> None:
        assert queries.refunds("USD", *ALL_OF_MARCH) == []


class TestCategoryFigures:
    def test_category_figures_give_units_sales_and_refunds_of_items_filed_directly_under_each_category(
        self, queries: ReportingQueries
    ) -> None:
        assert queries.category_figures("EUR", *ALL_OF_MARCH) == {
            "CHAIRS": CategoryFigures(9, eur(54171), eur(13175)),
            "FURNITURE": CategoryFigures(1, eur(17029), eur(0)),
            "LIGHT": CategoryFigures(4, eur(5522), eur(201)),
        }

    def test_category_figures_list_categories_that_only_had_refunds_in_the_window(
        self, queries: ReportingQueries
    ) -> None:
        assert queries.category_figures("EUR", utc(4, 8, 30), utc(4, 13)) == {
            "CHAIRS": CategoryFigures(0, eur(0), eur(13175)),
            "LIGHT": CategoryFigures(0, eur(0), eur(201)),
        }

    def test_category_figures_count_a_line_once_however_often_it_was_refunded(
        self, shop: ReportingShop, queries: ReportingQueries, clock: FixedClock
    ) -> None:
        clock.set(utc(4, 18))
        shop.payments.refund("pay-000003", eur(5000), RefundReason.GOODWILL, "goodwill-2")
        shop.payments.refund("pay-000003", eur(777), RefundReason.GOODWILL, "goodwill-3")

        figures = queries.category_figures("EUR", utc(3, 0), utc(4, 23))

        assert figures == {
            "CHAIRS": CategoryFigures(4, eur(27935), eur(15979)),
            "FURNITURE": CategoryFigures(1, eur(17029), eur(2973)),
            "LIGHT": CategoryFigures(0, eur(0), eur(201)),
        }

    def test_category_figures_are_empty_for_a_currency_without_orders(self, queries: ReportingQueries) -> None:
        assert queries.category_figures("CHF", *ALL_OF_MARCH) == {}


class TestCouponSales:
    def test_coupon_sales_count_each_payment_once_whatever_the_number_of_order_lines(
        self, queries: ReportingQueries
    ) -> None:
        assert queries.coupon_sales("EUR", *ALL_OF_MARCH) == [
            CouponSales("SPRING", 2, eur(37077), eur(3463)),
            CouponSales(None, 4, eur(39645), eur(0)),
        ]

    def test_coupon_sales_leave_out_declined_payments_and_other_currencies(self, queries: ReportingQueries) -> None:
        assert queries.coupon_sales("EUR", utc(4, 13), utc(4, 15)) == []
        assert queries.coupon_sales("USD", *ALL_OF_MARCH) == [CouponSales(None, 1, Money(1518, "USD"), Money(0, "USD"))]


class TestOrdersAndShipments:
    def test_order_counts_give_placed_orders_and_how_many_of_them_were_cancelled(
        self, queries: ReportingQueries
    ) -> None:
        assert queries.order_counts("EUR", *ALL_OF_MARCH) == (8, 3)
        assert queries.order_counts("EUR", utc(3, 15), utc(3, 15) + TICK) == (1, 1)
        assert queries.order_counts("EUR", utc(3, 14), utc(3, 15)) == (1, 0)
        assert queries.order_counts("USD", *ALL_OF_MARCH) == (1, 0)

    def test_dispatched_shipments_count_parcels_of_orders_in_the_currency_that_left_in_the_window(
        self, queries: ReportingQueries
    ) -> None:
        assert queries.dispatched_shipments("EUR", *ALL_OF_MARCH) == 3
        assert queries.dispatched_shipments("EUR", utc(2, 10), utc(3, 14, 30)) == 1
        assert queries.dispatched_shipments("USD", *ALL_OF_MARCH) == 1

    def test_deliveries_list_arrived_parcels_with_the_time_zone_of_their_warehouse(
        self, queries: ReportingQueries
    ) -> None:
        assert queries.deliveries("EUR", *ALL_OF_MARCH) == [
            Delivery(date(2026, 3, 3), utc(3, 23, 30), "Europe/Berlin"),
            Delivery(date(2026, 3, 6), utc(4, 10), "Europe/Berlin"),
        ]
        assert queries.deliveries("USD", *ALL_OF_MARCH) == []
