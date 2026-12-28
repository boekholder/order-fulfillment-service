from datetime import UTC, date, datetime

import pytest

from order_fulfillment.domain.common import Money
from order_fulfillment.domain.reporting import Delivery, ReportWindow, build_kpis

WINDOW = ReportWindow(date(2026, 3, 1), date(2026, 3, 31), "Europe/Berlin")
PROMISED = date(2026, 3, 3)


def utc(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 3, day, hour, minute, tzinfo=UTC)


class TestDelivery:
    @pytest.mark.parametrize(
        ("delivered_at", "time_zone", "expected"),
        [
            (utc(2, 9), "Europe/Berlin", True),
            (utc(3, 22, 59), "Europe/Berlin", True),
            (utc(3, 23, 0), "Europe/Berlin", False),
            (utc(3, 23, 30), "UTC", True),
            (utc(4, 0, 0), "UTC", False),
            (utc(4, 3), "America/New_York", True),
            (utc(4, 5), "America/New_York", False),
        ],
    )
    def test_delivery_is_on_time_when_it_arrives_by_the_promised_day_in_the_warehouse_time_zone(
        self, delivered_at: datetime, time_zone: str, expected: bool
    ) -> None:
        assert Delivery(PROMISED, delivered_at, time_zone).is_on_time is expected


class TestBuildKpis:
    def test_kpis_count_deliveries_and_compute_rates_and_average_order_value(self) -> None:
        deliveries = [
            Delivery(PROMISED, utc(3, 10), "Europe/Berlin"),
            Delivery(PROMISED, utc(3, 23, 30), "Europe/Berlin"),
            Delivery(date(2026, 3, 5), utc(4, 16), "Europe/Berlin"),
        ]

        kpis = build_kpis(WINDOW, "EUR", 8, 3, 5, Money(50003, "EUR"), 4, deliveries)

        assert (kpis.window, kpis.currency) == (WINDOW, "EUR")
        assert (kpis.orders_placed, kpis.orders_cancelled, kpis.cancellation_rate_bp) == (8, 3, 3750)
        assert (kpis.orders_paid, kpis.sales, kpis.average_order_value) == (5, Money(50003, "EUR"), Money(10001, "EUR"))
        assert (kpis.shipments_dispatched, kpis.shipments_delivered, kpis.shipments_on_time) == (4, 3, 2)
        assert kpis.on_time_rate_bp == 6667

    def test_kpis_have_no_rates_or_average_when_nothing_happened(self) -> None:
        kpis = build_kpis(WINDOW, "EUR", 0, 0, 0, Money(0, "EUR"), 0, [])

        assert (kpis.cancellation_rate_bp, kpis.average_order_value, kpis.on_time_rate_bp) == (None, None, None)
        assert (kpis.shipments_delivered, kpis.shipments_on_time) == (0, 0)
