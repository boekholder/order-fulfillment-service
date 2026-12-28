import sqlite3
from typing import Any

import pytest
from fastapi.testclient import TestClient

from order_fulfillment.api.app import build_services, create_app
from order_fulfillment.domain.common import FixedClock, SequentialIdGenerator
from order_fulfillment.domain.pricing import DiscountScope
from tests.services.orders_support import order_shop
from tests.services.pricing_support import discount

PLACED_AT = "2026-03-02T09:30:00Z"


@pytest.fixture
def client(connection: sqlite3.Connection, clock: FixedClock) -> TestClient:
    shop = order_shop(connection, clock)
    shop.pricing.define_discount(discount("SPRING", DiscountScope.ORDER, percent_bp=1000, coupon_code="SPRING"))
    return TestClient(create_app(build_services(connection, clock, SequentialIdGenerator("res"))))


def money(amount: str) -> dict[str, str]:
    return {"amount": amount, "currency": "EUR"}


def place(client: TestClient, **body: Any) -> dict[str, Any]:
    response = client.post("/orders", json=body)
    assert response.status_code == 201, response.text
    result: dict[str, Any] = response.json()
    return result


def standard_order(client: TestClient) -> dict[str, Any]:
    items = [{"sku": "CHAIR-OAK-L", "quantity": 3}, {"sku": "LAMP-BRASS", "quantity": 2}]
    return place(client, items=items, currency="EUR", destination="DE-EAST")


def test_post_orders_returns_placed_order_with_lines_totals_and_next_actions(client: TestClient) -> None:
    order = standard_order(client)

    assert order == {
        "id": "ord-000001",
        "status": "PLACED",
        "currency": "EUR",
        "coupon_code": None,
        "reservation_id": "res-000001",
        "destination": "DE-EAST",
        "placed_at": PLACED_AT,
        "updated_at": PLACED_AT,
        "cancellation_reason": None,
        "allowed_actions": ["PAY", "CANCEL"],
        "lines": [
            {
                "line_no": 1,
                "sku": "CHAIR-OAK-L",
                "quantity": 3,
                "unit_price": money("49.90"),
                "subtotal": money("149.70"),
                "discount": money("0.00"),
                "net": money("149.70"),
                "tax_rate_bp": 1900,
                "tax": money("28.44"),
                "gross": money("178.14"),
                "parts": [{"sku": "CHAIR-OAK-L", "quantity": 3, "shipped": 0}],
            },
            {
                "line_no": 2,
                "sku": "LAMP-BRASS",
                "quantity": 2,
                "unit_price": money("12.90"),
                "subtotal": money("25.80"),
                "discount": money("0.00"),
                "net": money("25.80"),
                "tax_rate_bp": 700,
                "tax": money("1.81"),
                "gross": money("27.61"),
                "parts": [{"sku": "LAMP-BRASS", "quantity": 2, "shipped": 0}],
            },
        ],
        "totals": {
            "subtotal": money("175.50"),
            "discount": money("0.00"),
            "net": money("175.50"),
            "tax": money("30.25"),
            "gross": money("205.75"),
        },
    }


def test_post_orders_applies_coupon_to_the_totals(client: TestClient) -> None:
    order = place(
        client,
        items=[{"sku": "CHAIR-OAK-L", "quantity": 3}],
        currency="EUR",
        destination="DE-EAST",
        coupon_code="SPRING",
    )

    assert order["coupon_code"] == "SPRING"
    assert order["totals"] == {
        "subtotal": money("149.70"),
        "discount": money("14.97"),
        "net": money("134.73"),
        "tax": money("25.60"),
        "gross": money("160.33"),
    }


def test_post_orders_returns_409_and_records_nothing_when_stock_is_insufficient(client: TestClient) -> None:
    response = client.post(
        "/orders", json={"items": [{"sku": "CHAIR-OAK-L", "quantity": 14}], "currency": "EUR", "destination": "DE-EAST"}
    )

    assert response.status_code == 409
    assert response.json()["error"] == "insufficient_stock"
    assert client.get("/orders").json() == []


def test_post_orders_returns_404_when_item_does_not_exist(client: TestClient) -> None:
    response = client.post(
        "/orders", json={"items": [{"sku": "SOFA-RED", "quantity": 1}], "currency": "EUR", "destination": "DE-EAST"}
    )

    assert response.status_code == 404
    assert response.json()["error"] == "unknown_item"


def test_post_orders_returns_422_when_no_items_are_given(client: TestClient) -> None:
    response = client.post("/orders", json={"items": [], "currency": "EUR", "destination": "DE-EAST"})

    assert response.status_code == 422
    assert response.json()["error"] == "invalid_order_request"


def test_post_orders_returns_422_when_quantity_is_not_an_integer(client: TestClient) -> None:
    response = client.post(
        "/orders", json={"items": [{"sku": "LAMP-BRASS", "quantity": "2"}], "currency": "EUR", "destination": "DE-EAST"}
    )

    assert response.status_code == 422


def test_get_order_returns_the_stored_order(client: TestClient) -> None:
    order = standard_order(client)

    response = client.get("/orders/ord-000001")

    assert response.status_code == 200
    assert response.json() == order


def test_get_order_returns_404_when_order_does_not_exist(client: TestClient) -> None:
    response = client.get("/orders/ord-000404")

    assert response.status_code == 404
    assert response.json()["error"] == "order_not_found"


def test_get_orders_lists_orders_and_filters_by_status(client: TestClient) -> None:
    standard_order(client)
    place(client, items=[{"sku": "CHAIR-ASH-M", "quantity": 1}], currency="EUR", destination="DE-EAST")
    assert client.post("/orders/ord-000001/cancel").status_code == 200

    all_ids = [order["id"] for order in client.get("/orders").json()]
    placed_ids = [order["id"] for order in client.get("/orders", params={"status": "PLACED"}).json()]
    cancelled_ids = [order["id"] for order in client.get("/orders", params={"status": "CANCELLED"}).json()]

    assert (all_ids, placed_ids, cancelled_ids) == (["ord-000001", "ord-000002"], ["ord-000002"], ["ord-000001"])


def test_get_orders_returns_422_when_status_is_unknown(client: TestClient) -> None:
    response = client.get("/orders", params={"status": "LOST"})

    assert response.status_code == 422
    assert response.json()["error"] == "invalid_order_request"


def test_cancel_order_returns_cancelled_order_and_frees_its_stock(client: TestClient) -> None:
    standard_order(client)

    response = client.post("/orders/ord-000001/cancel")

    assert response.status_code == 200
    body = response.json()
    assert (body["status"], body["cancellation_reason"], body["allowed_actions"]) == (
        "CANCELLED",
        "CUSTOMER_REQUEST",
        [],
    )
    assert client.get("/stock/CHAIR-OAK-L").json()["total_available"] == 13


def test_cancel_order_returns_409_when_order_is_already_cancelled(client: TestClient) -> None:
    standard_order(client)
    client.post("/orders/ord-000001/cancel")

    response = client.post("/orders/ord-000001/cancel")

    assert response.status_code == 409
    assert response.json()["error"] == "invalid_order_transition"
