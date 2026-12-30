import sqlite3
from datetime import timedelta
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


def test_post_orders_rounds_tax_of_half_a_cent_up(client: TestClient) -> None:
    order = place(client, items=[{"sku": "CHAIR-ASH-M", "quantity": 6}], currency="EUR", destination="DE-EAST")

    line = order["lines"][0]
    assert (line["net"], line["tax"], line["gross"]) == (money("223.50"), money("42.47"), money("265.97"))
    assert order["totals"]["tax"] == money("42.47")


def test_post_orders_splits_order_discount_in_proportion_to_the_line_amounts(client: TestClient) -> None:
    order = place(
        client,
        items=[{"sku": "CHAIR-OAK-L", "quantity": 1}, {"sku": "LAMP-BRASS", "quantity": 4}],
        currency="EUR",
        destination="DE-EAST",
        coupon_code="SPRING",
    )

    assert [(line["discount"], line["net"], line["tax"], line["gross"]) for line in order["lines"]] == [
        (money("4.99"), money("44.91"), money("8.53"), money("53.44")),
        (money("5.16"), money("46.44"), money("3.25"), money("49.69")),
    ]
    assert (order["totals"]["discount"], order["totals"]["gross"]) == (money("10.15"), money("103.13"))


def test_post_orders_charges_the_price_of_the_list_with_the_lowest_priority_value(client: TestClient) -> None:
    for code, priority, amount in (("PROMO", 2, "44.90"), ("OUTLET", 9, "39.90")):
        body = {"code": code, "name": code.title(), "currency": "EUR", "priority": priority, "valid_from": PLACED_AT}
        assert client.post("/price-lists", json=body).status_code == 201
        price = {"unit_price": money(amount)}
        assert client.put(f"/price-lists/{code}/prices/CHAIR-OAK-L", json=price).status_code == 200

    order = place(client, items=[{"sku": "CHAIR-OAK-L", "quantity": 2}], currency="EUR", destination="DE-EAST")

    line = order["lines"][0]
    assert (line["unit_price"], line["net"], line["tax"], line["gross"]) == (
        money("44.90"),
        money("89.80"),
        money("17.06"),
        money("106.86"),
    )


def test_post_orders_can_use_stock_of_a_reservation_that_has_expired(client: TestClient, clock: FixedClock) -> None:
    place(client, items=[{"sku": "CHAIR-ASH-M", "quantity": 6}], currency="EUR", destination="DE-EAST")
    clock.advance(timedelta(minutes=20))

    second = place(client, items=[{"sku": "CHAIR-ASH-M", "quantity": 6}], currency="EUR", destination="DE-EAST")

    assert (second["id"], second["reservation_id"]) == ("ord-000002", "res-000002")
    assert client.get("/reservations/res-000001").json()["status"] == "EXPIRED"
    assert client.get("/stock/CHAIR-ASH-M").json()["levels"] == [
        {"warehouse_code": "HAM", "sku": "CHAIR-ASH-M", "on_hand": 6, "reserved": 6, "available": 0}
    ]


def test_post_orders_returns_409_when_a_bundle_contains_a_discontinued_variant(client: TestClient) -> None:
    assert client.post("/items/LAMP-BRASS/discontinue").status_code == 200

    response = client.post(
        "/orders", json={"items": [{"sku": "SET-PAIR", "quantity": 1}], "currency": "EUR", "destination": "DE-EAST"}
    )

    assert response.status_code == 409
    assert response.json()["error"] == "item_not_sellable"
    assert client.get("/orders").json() == []
    assert client.get("/stock/CHAIR-OAK-L").json()["total_available"] == 13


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


def test_cancel_order_frees_the_stock_of_a_paid_order(client: TestClient) -> None:
    standard_order(client)
    paid = client.post(
        "/orders/ord-000001/payments", json={"payment_token": "tok_visa"}, headers={"Idempotency-Key": "key-1"}
    )
    assert paid.status_code == 201, paid.text

    response = client.post("/orders/ord-000001/cancel")

    assert (response.status_code, response.json()["status"]) == (200, "CANCELLED")
    assert client.get("/stock/CHAIR-OAK-L").json()["total_available"] == 13
    assert client.get("/stock/LAMP-BRASS").json()["total_available"] == 13


def test_post_orders_gives_stacked_discounts_when_together_they_take_more_than_an_exclusive_one(
    client: TestClient,
) -> None:
    rules = [
        {"code": "OAK-10", "scope": "ITEM", "target": "CHAIR-OAK-L", "percent_bp": 1000},
        {"code": "FURNITURE-8", "scope": "CATEGORY", "target": "FURNITURE", "percent_bp": 800, "priority": 1},
        {"code": "CLEARANCE-15", "scope": "ITEM", "target": "CHAIR-OAK-L", "percent_bp": 1500, "exclusive": True},
    ]
    for rule in rules:
        body = {"name": str(rule["code"]).title(), "kind": "PERCENTAGE", "valid_from": PLACED_AT, **rule}
        assert client.post("/discounts", json=body).status_code == 201

    order = place(client, items=[{"sku": "CHAIR-OAK-L", "quantity": 2}], currency="EUR", destination="DE-EAST")

    line = order["lines"][0]
    assert (line["subtotal"], line["discount"], line["net"], line["tax"], line["gross"]) == (
        money("99.80"),
        money("17.17"),
        money("82.63"),
        money("15.70"),
        money("98.33"),
    )


def test_post_orders_gives_the_odd_cent_of_an_order_discount_to_the_first_of_two_equal_lines(
    client: TestClient,
) -> None:
    assert client.put("/price-lists/BASE/prices/CHAIR-ASH-M", json={"unit_price": money("49.90")}).status_code == 200
    voucher = {
        "code": "WELCOME",
        "name": "Welcome voucher",
        "scope": "ORDER",
        "kind": "FIXED_AMOUNT",
        "amount": money("5.01"),
        "coupon_code": "WELCOME5",
        "valid_from": PLACED_AT,
    }
    assert client.post("/discounts", json=voucher).status_code == 201

    order = place(
        client,
        items=[{"sku": "CHAIR-OAK-L", "quantity": 1}, {"sku": "CHAIR-ASH-M", "quantity": 1}],
        currency="EUR",
        destination="DE-EAST",
        coupon_code="WELCOME5",
    )

    assert [(line["discount"], line["net"], line["tax"], line["gross"]) for line in order["lines"]] == [
        (money("2.51"), money("47.39"), money("9.00"), money("56.39")),
        (money("2.50"), money("47.40"), money("9.01"), money("56.41")),
    ]
    assert (order["totals"]["discount"], order["totals"]["gross"]) == (money("5.01"), money("112.80"))
