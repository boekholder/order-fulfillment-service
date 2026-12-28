from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from fractions import Fraction

from order_fulfillment.domain.common.money import Money, Rounding, sum_money
from order_fulfillment.domain.reporting.window import Bucket, Granularity, ReportWindow


def average(total: Money, count: int) -> Money | None:
    """The amount per item, rounded half up to whole cents; ``None`` when there is nothing to average over."""
    if count == 0:
        return None
    return total.multiply(Fraction(1, count), Rounding.HALF_UP)


def ratio_bp(part: int, whole: int) -> int | None:
    """``part`` as a share of ``whole`` in basis points, rounded half up; ``None`` when ``whole`` is zero."""
    if whole == 0:
        return None
    exact = Fraction(part * 10_000, whole)
    floor = exact.numerator // exact.denominator
    return floor + 1 if exact - floor >= Fraction(1, 2) else floor


@dataclass(frozen=True, slots=True)
class Booking:
    """Money that moved at an instant: a captured payment or a refund."""

    at: datetime
    amount: Money


@dataclass(frozen=True, slots=True)
class SalesFigures:
    """What came in and went out in a period.

    ``orders`` counts the captured payments and ``sales`` adds up their amounts, refunded or not. ``refunds`` is
    everything given back in the period, whenever the order was paid; ``revenue`` is what remains.
    """

    orders: int
    sales: Money
    refunds: Money

    @classmethod
    def zero(cls, currency: str) -> SalesFigures:
        return cls(0, Money.zero(currency), Money.zero(currency))

    @property
    def revenue(self) -> Money:
        return self.sales - self.refunds

    @property
    def average_order_value(self) -> Money | None:
        return average(self.sales, self.orders)


@dataclass(frozen=True, slots=True)
class SalesPeriod:
    bucket: Bucket
    figures: SalesFigures


@dataclass(frozen=True, slots=True)
class SalesReport:
    """Sales in one currency per period of a window; periods without any bookings are listed with zero figures."""

    window: ReportWindow
    granularity: Granularity
    currency: str
    periods: tuple[SalesPeriod, ...]
    total: SalesFigures


def build_sales_report(
    window: ReportWindow,
    granularity: Granularity,
    currency: str,
    payments: Sequence[Booking],
    refunds: Sequence[Booking],
) -> SalesReport:
    """Puts every booking, all of them within the window and in ``currency``, into the period of its local day."""
    sales: dict[date, list[Money]] = {}
    given_back: dict[date, list[Money]] = {}
    for payment in payments:
        sales.setdefault(window.bucket_start(payment.at, granularity), []).append(payment.amount)
    for refund in refunds:
        given_back.setdefault(window.bucket_start(refund.at, granularity), []).append(refund.amount)

    periods = tuple(
        SalesPeriod(
            bucket,
            SalesFigures(
                orders=len(sales.get(bucket.first_day, [])),
                sales=sum_money(sales.get(bucket.first_day, []), currency),
                refunds=sum_money(given_back.get(bucket.first_day, []), currency),
            ),
        )
        for bucket in window.buckets(granularity)
    )
    total = SalesFigures(
        orders=sum(period.figures.orders for period in periods),
        sales=sum_money([period.figures.sales for period in periods], currency),
        refunds=sum_money([period.figures.refunds for period in periods], currency),
    )
    return SalesReport(window, granularity, currency, periods, total)


@dataclass(frozen=True, slots=True)
class CouponSales:
    """Orders paid with one coupon, or without any coupon when ``coupon_code`` is ``None``.

    ``sales`` is what the customers paid for these orders, ``discount`` what all their discounts took off.
    """

    coupon_code: str | None
    orders: int
    sales: Money
    discount: Money

    @property
    def average_order_value(self) -> Money | None:
        return average(self.sales, self.orders)


@dataclass(frozen=True, slots=True)
class CouponReport:
    """Paid orders per coupon code in one currency; coupons nobody used in the window are not listed."""

    window: ReportWindow
    currency: str
    coupons: tuple[CouponSales, ...]
