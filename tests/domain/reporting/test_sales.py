from datetime import UTC, date, datetime, timedelta

import pytest
from hypothesis import given
from hypothesis import strategies as st

from order_fulfillment.domain.common import Money
from order_fulfillment.domain.reporting import (
    Booking,
    Bucket,
    CouponSales,
    Granularity,
    ReportWindow,
    SalesFigures,
    SalesPeriod,
    average,
    build_sales_report,
    ratio_bp,
)

BERLIN = "Europe/Berlin"
WINDOW = ReportWindow(date(2026, 3, 2), date(2026, 3, 5), BERLIN)


def eur(cents: int) -> Money:
    return Money(cents, "EUR")


def utc(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 3, day, hour, minute, tzinfo=UTC)


PAYMENTS = [
    Booking(utc(2, 9, 36), eur(20575)),
    Booking(utc(2, 23, 20), eur(4431)),
    Booking(utc(3, 14), eur(12345)),
    Booking(utc(4, 22, 59), eur(777)),
]
REFUNDS = [Booking(utc(4, 10), eur(1500)), Booking(utc(2, 23), eur(250))]


class TestAverageAndRatio:
    @pytest.mark.parametrize(
        ("cents", "count", "expected"),
        [(1000, 3, 333), (1001, 2, 501), (1003, 2, 502), (2000, 3, 667), (20575, 1, 20575)],
    )
    def test_average_rounds_half_up_to_whole_cents(self, cents: int, count: int, expected: int) -> None:
        assert average(eur(cents), count) == eur(expected)

    def test_average_is_none_when_there_is_nothing_to_average_over(self) -> None:
        assert average(eur(1000), 0) is None

    @pytest.mark.parametrize(
        ("part", "whole", "expected"),
        [(1, 3, 3333), (2, 3, 6667), (1, 8, 1250), (1, 32, 313), (3, 32, 938), (0, 5, 0), (5, 5, 10000)],
    )
    def test_ratio_bp_gives_the_share_in_basis_points_rounded_half_up(
        self, part: int, whole: int, expected: int
    ) -> None:
        assert ratio_bp(part, whole) == expected

    def test_ratio_bp_is_none_when_the_whole_is_zero(self) -> None:
        assert ratio_bp(0, 0) is None

    @given(st.integers(0, 10_000), st.integers(1, 10_000))
    def test_ratio_bp_differs_from_the_exact_share_by_at_most_half_a_basis_point(self, part: int, whole: int) -> None:
        result = ratio_bp(part, whole)

        assert result is not None
        assert abs(result * whole - part * 10_000) * 2 <= whole


class TestSalesFigures:
    def test_revenue_is_sales_minus_refunds(self) -> None:
        figures = SalesFigures(3, eur(16776), eur(1750))

        assert (figures.revenue, figures.average_order_value) == (eur(15026), eur(5592))

    def test_revenue_is_negative_when_more_was_refunded_than_sold(self) -> None:
        assert SalesFigures(1, eur(777), eur(1500)).revenue == eur(-723)

    def test_zero_figures_have_no_average_order_value(self) -> None:
        zero = SalesFigures.zero("USD")

        assert (zero.orders, zero.sales, zero.refunds, zero.average_order_value) == (
            0,
            Money(0, "USD"),
            Money(0, "USD"),
            None,
        )

    def test_coupon_sales_average_order_value_divides_sales_by_orders(self) -> None:
        coupon = CouponSales("SPRING", 3, eur(10001), eur(1250))

        assert coupon.average_order_value == eur(3334)


class TestBuildSalesReport:
    def test_daily_report_puts_each_booking_on_its_local_day(self) -> None:
        report = build_sales_report(WINDOW, Granularity.DAY, "EUR", PAYMENTS, REFUNDS)

        assert report.periods == (
            SalesPeriod(Bucket(date(2026, 3, 2), date(2026, 3, 2)), SalesFigures(1, eur(20575), eur(0))),
            SalesPeriod(Bucket(date(2026, 3, 3), date(2026, 3, 3)), SalesFigures(2, eur(16776), eur(250))),
            SalesPeriod(Bucket(date(2026, 3, 4), date(2026, 3, 4)), SalesFigures(1, eur(777), eur(1500))),
            SalesPeriod(Bucket(date(2026, 3, 5), date(2026, 3, 5)), SalesFigures(0, eur(0), eur(0))),
        )
        assert report.total == SalesFigures(4, eur(38128), eur(1750))
        assert (report.window, report.granularity, report.currency) == (WINDOW, Granularity.DAY, "EUR")

    def test_daily_report_in_utc_counts_late_evening_payments_for_the_same_day(self) -> None:
        window = ReportWindow(date(2026, 3, 2), date(2026, 3, 5), "UTC")

        report = build_sales_report(window, Granularity.DAY, "EUR", PAYMENTS, REFUNDS)

        assert [period.figures for period in report.periods] == [
            SalesFigures(2, eur(25006), eur(250)),
            SalesFigures(1, eur(12345), eur(0)),
            SalesFigures(1, eur(777), eur(1500)),
            SalesFigures(0, eur(0), eur(0)),
        ]

    def test_weekly_report_adds_up_the_days_of_the_window(self) -> None:
        report = build_sales_report(WINDOW, Granularity.WEEK, "EUR", PAYMENTS, REFUNDS)

        assert report.periods == (
            SalesPeriod(Bucket(date(2026, 3, 2), date(2026, 3, 5)), SalesFigures(4, eur(38128), eur(1750))),
        )

    def test_report_lists_zero_periods_when_nothing_was_booked(self) -> None:
        report = build_sales_report(WINDOW, Granularity.DAY, "USD", [], [])

        assert [period.figures for period in report.periods] == [SalesFigures.zero("USD")] * 4
        assert report.total == SalesFigures.zero("USD")

    def test_refund_without_payment_in_the_period_lowers_its_revenue(self) -> None:
        report = build_sales_report(WINDOW, Granularity.DAY, "EUR", [], [Booking(utc(5, 8), eur(990))])

        assert report.periods[3].figures.revenue == eur(-990)
        assert report.total.revenue == eur(-990)

    @given(
        st.lists(st.tuples(st.integers(0, 4 * 24 * 60 - 1), st.integers(1, 100_000)), max_size=12),
        st.lists(st.tuples(st.integers(0, 4 * 24 * 60 - 1), st.integers(1, 100_000)), max_size=6),
        st.sampled_from(Granularity),
    )
    def test_periods_add_up_to_the_total_and_every_booking_is_counted_once(
        self, payments: list[tuple[int, int]], refunds: list[tuple[int, int]], granularity: Granularity
    ) -> None:
        def bookings(raw: list[tuple[int, int]]) -> list[Booking]:
            return [Booking(WINDOW.start + timedelta(minutes=minute), eur(cents)) for minute, cents in raw]

        report = build_sales_report(WINDOW, granularity, "EUR", bookings(payments), bookings(refunds))

        assert report.total.orders == len(payments) == sum(p.figures.orders for p in report.periods)
        assert report.total.sales == eur(sum(cents for _, cents in payments))
        assert report.total.refunds == eur(sum(cents for _, cents in refunds))
        assert report.total.revenue.cents == sum(p.figures.revenue.cents for p in report.periods)
        for period in report.periods:
            inside = [
                cents
                for minute, cents in payments
                if period.bucket.first_day
                <= WINDOW.local_day(WINDOW.start + timedelta(minutes=minute))
                <= period.bucket.last_day
            ]
            assert (period.figures.orders, period.figures.sales) == (len(inside), eur(sum(inside)))
