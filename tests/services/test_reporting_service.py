import sqlite3
from datetime import date, time

import pytest

from order_fulfillment.domain.common import FixedClock, Money
from order_fulfillment.domain.reporting import (
    Bucket,
    CategoryFigures,
    CouponSales,
    Granularity,
    InvalidReportRequestError,
    SalesFigures,
    SalesPeriod,
)
from order_fulfillment.services.catalog import CatalogService
from order_fulfillment.services.reporting import ReportingService
from tests.services.orders_support import count_rows
from tests.services.reporting_support import BERLIN, FIRST_DAY, LAST_DAY, ReportingShop, reporting_shop


def eur(cents: int) -> Money:
    return Money(cents, "EUR")


def day(number: int) -> Bucket:
    return Bucket(date(2026, 3, number), date(2026, 3, number))


@pytest.fixture
def shop(connection: sqlite3.Connection, clock: FixedClock) -> ReportingShop:
    return reporting_shop(connection, clock)


class TestSalesReport:
    def test_sales_report_counts_payments_and_refunds_on_their_local_day_in_berlin(self, shop: ReportingShop) -> None:
        report = shop.reporting.sales_report(FIRST_DAY, LAST_DAY, BERLIN)

        assert report.periods == (
            SalesPeriod(day(2), SalesFigures(1, eur(20575), eur(0))),
            SalesPeriod(day(3), SalesFigures(2, eur(37077), eur(0))),
            SalesPeriod(day(4), SalesFigures(1, eur(11876), eur(13376))),
        )
        assert report.total == SalesFigures(4, eur(69528), eur(13376))
        assert (report.total.revenue, report.total.average_order_value) == (eur(56152), eur(17382))
        assert (report.currency, report.granularity, report.window.time_zone) == ("EUR", Granularity.DAY, BERLIN)

    def test_sales_report_in_utc_moves_payments_made_before_midnight_in_utc_to_the_earlier_day(
        self, shop: ReportingShop
    ) -> None:
        report = shop.reporting.sales_report(FIRST_DAY, LAST_DAY, "UTC")

        assert report.periods == (
            SalesPeriod(day(2), SalesFigures(1, eur(3989), eur(0))),
            SalesPeriod(day(3), SalesFigures(1, eur(33088), eur(0))),
            SalesPeriod(day(4), SalesFigures(3, eur(19070), eur(13376))),
        )

    def test_sales_report_groups_days_into_weeks(self, shop: ReportingShop) -> None:
        report = shop.reporting.sales_report(date(2026, 3, 1), date(2026, 3, 9), BERLIN, Granularity.WEEK)

        assert report.periods == (
            SalesPeriod(day(1), SalesFigures(0, eur(0), eur(0))),
            SalesPeriod(Bucket(date(2026, 3, 2), date(2026, 3, 8)), SalesFigures(6, eur(76722), eur(13376))),
            SalesPeriod(day(9), SalesFigures(0, eur(0), eur(0))),
        )

    def test_sales_report_covers_only_orders_in_the_requested_currency(self, shop: ReportingShop) -> None:
        report = shop.reporting.sales_report(FIRST_DAY, LAST_DAY, BERLIN, currency="USD")

        assert report.total == SalesFigures(1, Money(1518, "USD"), Money(0, "USD"))
        assert report.periods[2].figures.orders == 1

    def test_sales_report_is_all_zero_for_a_currency_nobody_paid_in(self, shop: ReportingShop) -> None:
        report = shop.reporting.sales_report(FIRST_DAY, LAST_DAY, BERLIN, currency="CHF")

        assert report.total == SalesFigures.zero("CHF")
        assert len(report.periods) == 3


class TestCategoryReport:
    def test_category_report_rolls_line_sales_and_refunds_up_the_category_tree(self, shop: ReportingShop) -> None:
        report = shop.reporting.category_report(FIRST_DAY, LAST_DAY, BERLIN)

        assert [(row.category.code, row.depth, row.figures) for row in report.rows] == [
            ("HOME", 0, CategoryFigures(11, eur(69528), eur(13376))),
            ("FURNITURE", 1, CategoryFigures(9, eur(66767), eur(13175))),
            ("CHAIRS", 2, CategoryFigures(8, eur(49738), eur(13175))),
            ("LIGHT", 1, CategoryFigures(2, eur(2761), eur(201))),
        ]
        assert report.total == CategoryFigures(11, eur(69528), eur(13376))

    def test_category_report_in_utc_leaves_out_the_payment_captured_before_the_window(
        self, shop: ReportingShop
    ) -> None:
        report = shop.reporting.category_report(FIRST_DAY, LAST_DAY, "UTC")

        assert [(row.category.code, row.figures) for row in report.rows] == [
            ("HOME", CategoryFigures(9, eur(56147), eur(13376))),
            ("FURNITURE", CategoryFigures(7, eur(53386), eur(13175))),
            ("CHAIRS", CategoryFigures(6, eur(36357), eur(13175))),
            ("LIGHT", CategoryFigures(2, eur(2761), eur(201))),
        ]

    @pytest.mark.parametrize("time_zone", [BERLIN, "UTC", "America/New_York", "Asia/Tokyo"])
    def test_category_report_total_matches_the_sales_report_total(self, shop: ReportingShop, time_zone: str) -> None:
        sales = shop.reporting.sales_report(date(2026, 3, 1), date(2026, 3, 5), time_zone).total
        categories = shop.reporting.category_report(date(2026, 3, 1), date(2026, 3, 5), time_zone).total

        assert (categories.sales, categories.refunds) == (sales.sales, sales.refunds)

    def test_category_report_is_empty_when_nothing_happened_in_the_window(self, shop: ReportingShop) -> None:
        report = shop.reporting.category_report(date(2026, 2, 1), date(2026, 2, 28), BERLIN)

        assert (report.rows, report.total) == ((), CategoryFigures.zero("EUR"))


class TestCouponReport:
    def test_coupon_report_lists_used_coupons_first_and_orders_without_coupon_last(self, shop: ReportingShop) -> None:
        report = shop.reporting.coupon_report(FIRST_DAY, LAST_DAY, BERLIN)

        assert report.coupons == (
            CouponSales("SPRING", 2, eur(37077), eur(3463)),
            CouponSales(None, 2, eur(32451), eur(0)),
        )

    def test_coupon_report_sales_add_up_to_the_sales_report_total(self, shop: ReportingShop) -> None:
        coupons = shop.reporting.coupon_report(date(2026, 3, 1), date(2026, 3, 5), BERLIN).coupons
        sales = shop.reporting.sales_report(date(2026, 3, 1), date(2026, 3, 5), BERLIN).total

        assert sum(c.orders for c in coupons) == sales.orders == 6
        assert eur(sum(c.sales.cents for c in coupons)) == sales.sales

    def test_coupon_report_has_only_the_no_coupon_row_when_no_coupon_was_used(self, shop: ReportingShop) -> None:
        report = shop.reporting.coupon_report(date(2026, 3, 5), date(2026, 3, 5), BERLIN)

        assert report.coupons == (CouponSales(None, 2, eur(7194), eur(0)),)


class TestKpis:
    def test_kpis_in_berlin_count_orders_payments_and_parcels_of_the_window(self, shop: ReportingShop) -> None:
        kpis = shop.reporting.kpis(FIRST_DAY, LAST_DAY, BERLIN)

        assert (kpis.orders_placed, kpis.orders_cancelled, kpis.cancellation_rate_bp) == (6, 3, 5000)
        assert (kpis.orders_paid, kpis.sales, kpis.average_order_value) == (4, eur(69528), eur(17382))
        assert (kpis.shipments_dispatched, kpis.shipments_delivered, kpis.shipments_on_time) == (3, 2, 1)
        assert kpis.on_time_rate_bp == 5000

    def test_kpis_judge_punctuality_in_the_time_zone_a_warehouse_was_last_connected_with(
        self, shop: ReportingShop
    ) -> None:
        shop.shipping.connect_warehouse("BER", "H-BER", "UTC", time(15, 0))

        kpis = shop.reporting.kpis(FIRST_DAY, LAST_DAY, BERLIN)

        assert (kpis.shipments_dispatched, kpis.shipments_delivered, kpis.shipments_on_time) == (3, 2, 2)
        assert kpis.on_time_rate_bp == 10000

    def test_kpis_judge_punctuality_in_the_warehouse_time_zone_whatever_the_report_time_zone(
        self, shop: ReportingShop
    ) -> None:
        kpis = shop.reporting.kpis(FIRST_DAY, LAST_DAY, "UTC")

        assert (kpis.orders_placed, kpis.orders_cancelled, kpis.cancellation_rate_bp) == (7, 3, 4286)
        assert (kpis.orders_paid, kpis.sales, kpis.average_order_value) == (5, eur(56147), eur(11229))
        assert (kpis.shipments_dispatched, kpis.shipments_delivered, kpis.shipments_on_time) == (3, 2, 1)

    def test_kpis_for_another_currency_cover_only_its_orders_and_their_parcels(self, shop: ReportingShop) -> None:
        kpis = shop.reporting.kpis(FIRST_DAY, LAST_DAY, BERLIN, "USD")

        assert (kpis.orders_placed, kpis.orders_cancelled, kpis.orders_paid) == (1, 0, 1)
        assert (kpis.sales, kpis.shipments_dispatched, kpis.shipments_delivered) == (Money(1518, "USD"), 1, 0)
        assert kpis.on_time_rate_bp is None


class TestRequests:
    def test_reports_raise_invalid_report_request_when_currency_is_malformed(self, shop: ReportingShop) -> None:
        with pytest.raises(InvalidReportRequestError, match="invalid currency code: 'eur'"):
            shop.reporting.sales_report(FIRST_DAY, LAST_DAY, BERLIN, currency="eur")
        with pytest.raises(InvalidReportRequestError):
            shop.reporting.category_report(FIRST_DAY, LAST_DAY, BERLIN, currency="EURO")
        with pytest.raises(InvalidReportRequestError):
            shop.reporting.coupon_report(FIRST_DAY, LAST_DAY, BERLIN, currency="")
        with pytest.raises(InvalidReportRequestError):
            shop.reporting.kpis(FIRST_DAY, LAST_DAY, BERLIN, currency="E1R")

    def test_reports_raise_invalid_report_request_when_time_zone_is_unknown(self, shop: ReportingShop) -> None:
        with pytest.raises(InvalidReportRequestError, match="unknown time zone"):
            shop.reporting.kpis(FIRST_DAY, LAST_DAY, "Europe/Atlantis")

    def test_reports_raise_invalid_report_request_when_window_is_reversed(self, shop: ReportingShop) -> None:
        with pytest.raises(InvalidReportRequestError, match="before it starts"):
            shop.reporting.category_report(LAST_DAY, FIRST_DAY, BERLIN)

    def test_reports_use_the_configured_base_currency_by_default(
        self, shop: ReportingShop, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        usd_reporting = ReportingService(connection, CatalogService(connection, clock), base_currency="USD")

        report = usd_reporting.sales_report(FIRST_DAY, LAST_DAY, BERLIN)

        assert (report.currency, report.total.sales) == ("USD", Money(1518, "USD"))

    def test_service_rejects_a_malformed_base_currency(self, connection: sqlite3.Connection, clock: FixedClock) -> None:
        with pytest.raises(ValueError, match="invalid base currency"):
            ReportingService(connection, CatalogService(connection, clock), base_currency="usd")

    def test_reports_write_nothing_and_leave_no_transaction_open(
        self, shop: ReportingShop, connection: sqlite3.Connection
    ) -> None:
        tables = ("orders", "payments", "refunds", "shipments", "outbox")
        before = {table: count_rows(connection, table) for table in tables}

        shop.reporting.sales_report(FIRST_DAY, LAST_DAY, BERLIN)
        shop.reporting.category_report(FIRST_DAY, LAST_DAY, BERLIN)
        shop.reporting.coupon_report(FIRST_DAY, LAST_DAY, BERLIN)
        shop.reporting.kpis(FIRST_DAY, LAST_DAY, BERLIN)

        assert {table: count_rows(connection, table) for table in tables} == before
        assert not connection.in_transaction
