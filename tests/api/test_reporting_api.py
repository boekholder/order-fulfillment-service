import sqlite3
from typing import Any

import pytest
from fastapi.testclient import TestClient

from order_fulfillment.api.app import build_services, create_app
from order_fulfillment.domain.common import FixedClock, SequentialIdGenerator
from tests.services.reporting_support import reporting_shop

BERLIN_WINDOW = {"from": "2026-03-02", "to": "2026-03-04", "time_zone": "Europe/Berlin"}


@pytest.fixture
def client(connection: sqlite3.Connection, clock: FixedClock) -> TestClient:
    """The few days of business of ``reporting_shop``."""
    reporting_shop(connection, clock)
    return TestClient(create_app(build_services(connection, clock, SequentialIdGenerator("res"))))


def money(amount: str, currency: str = "EUR") -> dict[str, str]:
    return {"amount": amount, "currency": currency}


def window(first_day: str, last_day: str, time_zone: str, currency: str = "EUR") -> dict[str, str]:
    return {"first_day": first_day, "last_day": last_day, "time_zone": time_zone, "currency": currency}


def figures(orders: int, sales: str, refunds: str, revenue: str, average: str | None) -> dict[str, Any]:
    return {
        "orders": orders,
        "sales": money(sales),
        "refunds": money(refunds),
        "revenue": money(revenue),
        "average_order_value": None if average is None else money(average),
    }


def one_day(day: str) -> dict[str, str]:
    return {"first_day": day, "last_day": day}


REPORTS = ["/reports/sales", "/reports/sales-by-category", "/reports/coupons", "/reports/kpis"]


class TestSalesEndpoint:
    def test_get_sales_returns_daily_figures_and_total_for_the_berlin_window(self, client: TestClient) -> None:
        response = client.get("/reports/sales", params=BERLIN_WINDOW)

        assert response.status_code == 200, response.text
        assert response.json() == {
            "window": window("2026-03-02", "2026-03-04", "Europe/Berlin"),
            "granularity": "DAY",
            "periods": [
                {**one_day("2026-03-02"), **figures(1, "205.75", "0.00", "205.75", "205.75")},
                {**one_day("2026-03-03"), **figures(2, "370.77", "0.00", "370.77", "185.39")},
                {**one_day("2026-03-04"), **figures(1, "118.76", "133.76", "-15.00", "118.76")},
            ],
            "total": figures(4, "695.28", "133.76", "561.52", "173.82"),
        }

    def test_get_sales_groups_by_month_and_defaults_to_utc(self, client: TestClient) -> None:
        params = {"from": "2026-02-20", "to": "2026-03-04", "granularity": "MONTH"}

        response = client.get("/reports/sales", params=params)

        assert response.status_code == 200, response.text
        body = response.json()
        assert body["window"] == window("2026-02-20", "2026-03-04", "UTC")
        assert [(p["first_day"], p["last_day"], p["orders"], p["sales"]) for p in body["periods"]] == [
            ("2026-02-20", "2026-02-28", 0, money("0.00")),
            ("2026-03-01", "2026-03-04", 6, money("767.22")),
        ]
        assert body["periods"][0]["average_order_value"] is None

    def test_get_sales_reports_other_currencies_when_asked(self, client: TestClient) -> None:
        response = client.get("/reports/sales", params={**BERLIN_WINDOW, "currency": "USD"})

        assert response.status_code == 200, response.text
        assert response.json()["total"]["sales"] == money("15.18", "USD")

    def test_get_sales_returns_422_when_granularity_is_unknown(self, client: TestClient) -> None:
        response = client.get("/reports/sales", params={**BERLIN_WINDOW, "granularity": "YEAR"})

        assert (response.status_code, response.json()["error"]) == (422, "invalid_report_request")


class TestCategoryEndpoint:
    def test_get_sales_by_category_returns_the_rolled_up_category_tree(self, client: TestClient) -> None:
        response = client.get("/reports/sales-by-category", params=BERLIN_WINDOW)

        assert response.status_code == 200, response.text
        assert response.json() == {
            "window": window("2026-03-02", "2026-03-04", "Europe/Berlin"),
            "categories": [
                {
                    "code": "HOME",
                    "name": "Home",
                    "parent_code": None,
                    "depth": 0,
                    "units": 11,
                    "sales": money("695.28"),
                    "refunds": money("133.76"),
                    "revenue": money("561.52"),
                },
                {
                    "code": "FURNITURE",
                    "name": "Furniture",
                    "parent_code": "HOME",
                    "depth": 1,
                    "units": 9,
                    "sales": money("667.67"),
                    "refunds": money("131.75"),
                    "revenue": money("535.92"),
                },
                {
                    "code": "CHAIRS",
                    "name": "Chairs",
                    "parent_code": "FURNITURE",
                    "depth": 2,
                    "units": 8,
                    "sales": money("497.38"),
                    "refunds": money("131.75"),
                    "revenue": money("365.63"),
                },
                {
                    "code": "LIGHT",
                    "name": "Lighting",
                    "parent_code": "HOME",
                    "depth": 1,
                    "units": 2,
                    "sales": money("27.61"),
                    "refunds": money("2.01"),
                    "revenue": money("25.60"),
                },
            ],
            "total": {"units": 11, "sales": money("695.28"), "refunds": money("133.76"), "revenue": money("561.52")},
        }


class TestCouponEndpoint:
    def test_get_coupons_lists_coupon_codes_and_orders_without_coupon(self, client: TestClient) -> None:
        response = client.get("/reports/coupons", params=BERLIN_WINDOW)

        assert response.status_code == 200, response.text
        assert response.json() == {
            "window": window("2026-03-02", "2026-03-04", "Europe/Berlin"),
            "coupons": [
                {
                    "coupon_code": "SPRING",
                    "orders": 2,
                    "sales": money("370.77"),
                    "discount": money("34.63"),
                    "average_order_value": money("185.39"),
                },
                {
                    "coupon_code": None,
                    "orders": 2,
                    "sales": money("324.51"),
                    "discount": money("0.00"),
                    "average_order_value": money("162.26"),
                },
            ],
        }


class TestKpiEndpoint:
    def test_get_kpis_returns_order_payment_and_delivery_figures(self, client: TestClient) -> None:
        response = client.get("/reports/kpis", params=BERLIN_WINDOW)

        assert response.status_code == 200, response.text
        assert response.json() == {
            "window": window("2026-03-02", "2026-03-04", "Europe/Berlin"),
            "orders_placed": 6,
            "orders_cancelled": 3,
            "cancellation_rate_bp": 5000,
            "orders_paid": 4,
            "sales": money("695.28"),
            "average_order_value": money("173.82"),
            "shipments_dispatched": 3,
            "shipments_delivered": 2,
            "shipments_on_time": 1,
            "on_time_rate_bp": 5000,
        }

    def test_get_kpis_returns_null_rates_when_nothing_happened(self, client: TestClient) -> None:
        response = client.get("/reports/kpis", params={"from": "2026-02-01", "to": "2026-02-28"})

        assert response.status_code == 200, response.text
        body = response.json()
        assert body["cancellation_rate_bp"] is None
        assert body["average_order_value"] is None
        assert body["on_time_rate_bp"] is None


class TestRequestErrors:
    @pytest.mark.parametrize(
        ("path", "params"),
        list(
            zip(
                REPORTS,
                [
                    {**BERLIN_WINDOW, "time_zone": "Europe/Atlantis"},
                    {**BERLIN_WINDOW, "from": "2026-03-05"},
                    {**BERLIN_WINDOW, "from": "2025-01-01"},
                    {**BERLIN_WINDOW, "currency": "eur"},
                ],
                strict=True,
            )
        ),
    )
    def test_reports_return_422_invalid_report_request_for_a_bad_window_or_currency(
        self, client: TestClient, path: str, params: dict[str, str]
    ) -> None:
        response = client.get(path, params=params)

        assert (response.status_code, response.json()["error"]) == (422, "invalid_report_request")

    def test_reports_return_422_when_a_day_is_missing_or_malformed(self, client: TestClient) -> None:
        assert client.get("/reports/kpis", params={"to": "2026-03-04"}).status_code == 422
        assert client.get("/reports/kpis", params={"from": "2026-03-02", "to": "4.3.2026"}).status_code == 422

    def test_get_sales_returns_422_when_window_ends_before_it_starts(self, client: TestClient) -> None:
        response = client.get("/reports/sales", params={"from": "2026-03-04", "to": "2026-03-02"})

        assert response.status_code == 422
        assert response.json() == {
            "error": "invalid_report_request",
            "message": "the window ends on 2026-03-02, before it starts on 2026-03-04",
        }
