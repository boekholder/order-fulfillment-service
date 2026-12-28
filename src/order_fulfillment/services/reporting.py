from __future__ import annotations

import sqlite3
from datetime import date

from order_fulfillment.domain.pricing import is_valid_currency
from order_fulfillment.domain.reporting import (
    CategoryReport,
    CouponReport,
    Granularity,
    InvalidReportRequestError,
    Kpis,
    ReportWindow,
    SalesReport,
    build_category_report,
    build_kpis,
    build_sales_report,
)
from order_fulfillment.persistence.database import read_snapshot
from order_fulfillment.persistence.reporting import ReportingQueries
from order_fulfillment.services.catalog import CatalogService


class ReportingService:
    """Reports over orders, payments and shipments. Nothing is written.

    Every report covers the local days ``first_day`` to ``last_day`` in ``time_zone`` and the orders in one currency,
    ``base_currency`` unless another is asked for. Amounts are never converted between currencies. Each report reads
    a single snapshot of the database, so its figures fit together even while orders keep coming in.
    """

    def __init__(self, connection: sqlite3.Connection, catalog: CatalogService, base_currency: str = "EUR") -> None:
        if not is_valid_currency(base_currency):
            raise ValueError(f"invalid base currency: {base_currency!r}")
        self._connection = connection
        self._catalog = catalog
        self._base_currency = base_currency
        self._queries = ReportingQueries(connection)

    def sales_report(
        self,
        first_day: date,
        last_day: date,
        time_zone: str,
        granularity: Granularity = Granularity.DAY,
        currency: str | None = None,
    ) -> SalesReport:
        """Sales, refunds and revenue per day, week or month."""
        window, currency = self._scope(first_day, last_day, time_zone, currency)
        with read_snapshot(self._connection):
            payments = self._queries.captured_payments(currency, window.start, window.end)
            refunds = self._queries.refunds(currency, window.start, window.end)
        return build_sales_report(window, granularity, currency, payments, refunds)

    def category_report(
        self, first_day: date, last_day: date, time_zone: str, currency: str | None = None
    ) -> CategoryReport:
        """Sales and refunds per category of the catalog, each category including those below it."""
        window, currency = self._scope(first_day, last_day, time_zone, currency)
        with read_snapshot(self._connection):
            own = self._queries.category_figures(currency, window.start, window.end)
            categories = self._catalog.list_categories()
        return build_category_report(window, currency, categories, own)

    def coupon_report(
        self, first_day: date, last_day: date, time_zone: str, currency: str | None = None
    ) -> CouponReport:
        """Paid orders per coupon code, orders without a coupon last."""
        window, currency = self._scope(first_day, last_day, time_zone, currency)
        coupons = self._queries.coupon_sales(currency, window.start, window.end)
        return CouponReport(window, currency, tuple(coupons))

    def kpis(self, first_day: date, last_day: date, time_zone: str, currency: str | None = None) -> Kpis:
        window, currency = self._scope(first_day, last_day, time_zone, currency)
        start, end = window.start, window.end
        with read_snapshot(self._connection):
            placed, cancelled = self._queries.order_counts(currency, start, end)
            paid, sales = self._queries.payment_totals(currency, start, end)
            dispatched = self._queries.dispatched_shipments(currency, start, end)
            deliveries = self._queries.deliveries(currency, start, end)
        return build_kpis(window, currency, placed, cancelled, paid, sales, dispatched, deliveries)

    def _scope(self, first_day: date, last_day: date, time_zone: str, currency: str | None) -> tuple[ReportWindow, str]:
        if currency is None:
            currency = self._base_currency
        elif not is_valid_currency(currency):
            raise InvalidReportRequestError(f"invalid currency code: {currency!r}")
        return ReportWindow(first_day, last_day, time_zone), currency
