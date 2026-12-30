import sqlite3
from datetime import timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient

from order_fulfillment.api.app import build_services, create_app
from order_fulfillment.domain.common import FixedClock, SequentialIdGenerator
from tests.conftest import START
from tests.services.orders_support import order_shop

SHIPPED_AT = "2026-03-02T10:30:00Z"
DELIVERED_AT = "2026-03-05T12:00:00Z"


@pytest.fixture
def client(connection: sqlite3.Connection, clock: FixedClock) -> TestClient:
    """``ord-000001`` to DE-SOUTH with 1 SET-PAIR and 9 LAMP-BRASS, reserved in HAM and BER, paid as ``pay-000001``."""
    order_shop(connection, clock)
    test_client = TestClient(create_app(build_services(connection, clock, SequentialIdGenerator("res"))))
    items = [{"sku": "SET-PAIR", "quantity": 1}, {"sku": "LAMP-BRASS", "quantity": 9}]
    response = test_client.post("/orders", json={"items": items, "currency": "EUR", "destination": "DE-SOUTH"})
    assert response.status_code == 201, response.text
    clock.set(START + timedelta(minutes=5))
    paid = test_client.post(
        "/orders/ord-000001/payments", json={"payment_token": "tok_visa"}, headers={"Idempotency-Key": "key-1"}
    )
    assert paid.status_code == 201, paid.text
    clock.set(START + timedelta(hours=1))
    return test_client


def money(amount: str) -> dict[str, str]:
    return {"amount": amount, "currency": "EUR"}


def ship(client: TestClient, warehouse_code: str, order_id: str = "ord-000001") -> Any:
    return client.post(f"/orders/{order_id}/shipments", json={"warehouse_code": warehouse_code})


def ham_shipment() -> dict[str, Any]:
    return {
        "id": "shp-000001",
        "order_id": "ord-000001",
        "warehouse_code": "HAM",
        "zone_code": "DE-SOUTH",
        "status": "IN_TRANSIT",
        "items": [{"sku": "CHAIR-OAK-L", "quantity": 2}, {"sku": "LAMP-BRASS", "quantity": 9}],
        "weight": {"actual_grams": 22900, "volumetric_grams": 64080, "chargeable_grams": 64080},
        "route": ["H-HAM", "H-FRA", "H-MUC"],
        "cost": money("45.30"),
        "dispatched_at": SHIPPED_AT,
        "dispatch_date": "2026-03-02",
        "promised_date": "2026-03-06",
        "delivered_at": None,
    }


class TestNetworkEndpoints:
    def test_post_hub_returns_201_and_the_hub_appears_in_the_list(self, client: TestClient) -> None:
        response = client.post("/shipping/hubs", json={"code": "H-KOE", "name": "Köln"})

        assert (response.status_code, response.json()) == (201, {"code": "H-KOE", "name": "Köln"})
        assert [hub["code"] for hub in client.get("/shipping/hubs").json()] == [
            "H-BER",
            "H-FRA",
            "H-HAM",
            "H-KOE",
            "H-LEJ",
            "H-MUC",
        ]

    def test_post_hub_returns_409_when_code_is_taken(self, client: TestClient) -> None:
        response = client.post("/shipping/hubs", json={"code": "H-BER", "name": "Berlin"})

        assert (response.status_code, response.json()["error"]) == (409, "duplicate_hub")

    def test_post_hub_returns_422_when_code_is_malformed(self, client: TestClient) -> None:
        response = client.post("/shipping/hubs", json={"code": "köln", "name": "Köln"})

        assert (response.status_code, response.json()["error"]) == (422, "invalid_shipping_setup")

    def test_put_lane_sets_cost_and_days_and_changes_the_route(self, client: TestClient) -> None:
        response = client.put("/shipping/lanes/H-HAM/H-MUC", json={"cost": money("5.99"), "transit_days": 1})

        assert response.status_code == 200
        assert response.json() == {"origin": "H-HAM", "destination": "H-MUC", "cost": money("5.99"), "transit_days": 1}
        assert {"origin": "H-HAM", "destination": "H-MUC", "cost": money("5.99"), "transit_days": 1} in client.get(
            "/shipping/lanes"
        ).json()
        route = client.get("/shipping/routes", params={"origin": "H-HAM", "destination": "H-MUC"}).json()
        assert route == {"hubs": ["H-HAM", "H-MUC"], "cost": money("5.99"), "transit_days": 1}

    def test_put_lane_returns_404_when_a_hub_is_unknown(self, client: TestClient) -> None:
        response = client.put("/shipping/lanes/H-HAM/H-KOE", json={"cost": money("5.99"), "transit_days": 1})

        assert (response.status_code, response.json()["error"]) == (404, "unknown_hub")

    def test_get_route_returns_the_cheapest_route(self, client: TestClient) -> None:
        response = client.get("/shipping/routes", params={"origin": "H-BER", "destination": "H-MUC"})

        assert response.json() == {"hubs": ["H-BER", "H-LEJ", "H-MUC"], "cost": money("5.50"), "transit_days": 2}

    def test_get_route_returns_409_when_no_lanes_lead_there(self, client: TestClient) -> None:
        response = client.get("/shipping/routes", params={"origin": "H-MUC", "destination": "H-HAM"})

        assert (response.status_code, response.json()["error"]) == (409, "no_route")

    def test_put_dispatch_point_connects_warehouse_with_local_cutoff(self, client: TestClient) -> None:
        body = {"hub_code": "H-LEJ", "time_zone": "Europe/Berlin", "cutoff": "16:30"}

        response = client.put("/warehouses/BER/dispatch", json=body)

        expected = {"warehouse_code": "BER", "hub_code": "H-LEJ", "time_zone": "Europe/Berlin", "cutoff": "16:30:00"}
        assert (response.status_code, response.json()) == (200, expected)
        assert client.get("/shipping/dispatch-points").json()[0] == expected

    def test_put_dispatch_point_returns_422_when_time_zone_is_unknown(self, client: TestClient) -> None:
        body = {"hub_code": "H-BER", "time_zone": "Mars/Olympus", "cutoff": "15:00"}

        response = client.put("/warehouses/BER/dispatch", json=body)

        assert (response.status_code, response.json()["error"]) == (422, "invalid_shipping_setup")

    def test_put_dispatch_point_returns_404_when_warehouse_is_unknown(self, client: TestClient) -> None:
        body = {"hub_code": "H-BER", "time_zone": "Europe/Berlin", "cutoff": "15:00"}

        response = client.put("/warehouses/MUC/dispatch", json=body)

        assert (response.status_code, response.json()["error"]) == (404, "unknown_warehouse")

    def test_post_zone_returns_201_and_the_zone_appears_in_the_list(self, client: TestClient) -> None:
        body = {"code": "DE-WEST", "name": "West", "hub_code": "H-FRA", "delivery_days": 2}

        response = client.post("/shipping/zones", json=body)

        assert (response.status_code, response.json()) == (201, body)
        assert client.get("/shipping/zones").json()[-1] == body

    def test_post_zone_returns_409_when_code_is_taken(self, client: TestClient) -> None:
        body = {"code": "DE-EAST", "name": "Ost", "hub_code": "H-BER", "delivery_days": 1}

        assert client.post("/shipping/zones", json=body).json()["error"] == "duplicate_zone"

    def test_put_tariff_replaces_the_brackets_and_get_returns_them_by_weight(self, client: TestClient) -> None:
        brackets = [{"max_grams": 40000, "price": money("24.90")}, {"max_grams": 5000, "price": money("6.90")}]

        response = client.put("/shipping/tariff", json={"brackets": brackets})

        expected = {"brackets": [brackets[1], brackets[0]]}
        assert (response.status_code, response.json()) == (200, expected)
        assert client.get("/shipping/tariff").json() == expected

    def test_put_tariff_returns_422_when_a_heavier_bracket_is_cheaper(self, client: TestClient) -> None:
        brackets = [{"max_grams": 40000, "price": money("4.90")}, {"max_grams": 5000, "price": money("6.90")}]

        response = client.put("/shipping/tariff", json={"brackets": brackets})

        assert (response.status_code, response.json()["error"]) == (422, "invalid_shipping_setup")
        assert client.get("/shipping/tariff").json()["brackets"][0] == {"max_grams": 2000, "price": money("4.90")}

    def test_put_tariff_accepts_neighbouring_brackets_with_the_same_price(self, client: TestClient) -> None:
        brackets = [
            {"max_grams": 5000, "price": money("6.90")},
            {"max_grams": 20000, "price": money("6.90")},
            {"max_grams": 40000, "price": money("24.90")},
        ]

        response = client.put("/shipping/tariff", json={"brackets": brackets})

        assert (response.status_code, response.json()) == (200, {"brackets": brackets})
        assert client.get("/shipping/tariff").json() == {"brackets": brackets}

    def test_put_tariff_keeps_bracket_prices_to_the_cent(self, client: TestClient) -> None:
        brackets = [{"max_grams": 2000, "price": money("1.15")}, {"max_grams": 10000, "price": money("8.90")}]

        response = client.put("/shipping/tariff", json={"brackets": brackets})

        assert (response.status_code, response.json()) == (200, {"brackets": brackets})
        assert client.get("/shipping/tariff").json() == {"brackets": brackets}

    def test_post_holiday_returns_201_and_rejects_the_same_day_twice(self, client: TestClient) -> None:
        body = {"day": "2026-05-01", "name": "Labour Day"}

        assert client.post("/shipping/holidays", json=body).status_code == 201
        assert client.post("/shipping/holidays", json=body).json()["error"] == "duplicate_holiday"
        assert client.get("/shipping/holidays").json()[-1] == body


class TestShipmentEndpoints:
    def test_post_order_returns_404_when_destination_zone_is_unknown(self, client: TestClient) -> None:
        body = {"items": [{"sku": "LAMP-BRASS", "quantity": 1}], "currency": "EUR", "destination": "AT-VIE"}

        response = client.post("/orders", json=body)

        assert (response.status_code, response.json()["error"]) == (404, "unknown_zone")

    def test_get_shipping_plan_lists_one_parcel_per_warehouse(self, client: TestClient) -> None:
        response = client.get("/orders/ord-000001/shipping-plan")

        assert response.status_code == 200
        assert response.json() == [
            {
                "warehouse_code": "BER",
                "zone_code": "DE-SOUTH",
                "items": [{"sku": "LAMP-BRASS", "quantity": 1}],
                "weight": {"actual_grams": 900, "volumetric_grams": 3280, "chargeable_grams": 3280},
                "route": ["H-BER", "H-LEJ", "H-MUC"],
                "transit_days": 2,
                "cost": money("14.40"),
                "dispatch_date": "2026-03-02",
                "delivery_date": "2026-03-06",
            },
            {
                "warehouse_code": "HAM",
                "zone_code": "DE-SOUTH",
                "items": [{"sku": "CHAIR-OAK-L", "quantity": 2}, {"sku": "LAMP-BRASS", "quantity": 9}],
                "weight": {"actual_grams": 22900, "volumetric_grams": 64080, "chargeable_grams": 64080},
                "route": ["H-HAM", "H-FRA", "H-MUC"],
                "transit_days": 2,
                "cost": money("45.30"),
                "dispatch_date": "2026-03-02",
                "delivery_date": "2026-03-06",
            },
        ]

    def test_post_shipment_returns_201_with_the_dispatched_parcel(self, client: TestClient) -> None:
        response = ship(client, "HAM")

        assert (response.status_code, response.json()) == (201, ham_shipment())
        assert client.get("/shipments/shp-000001").json() == ham_shipment()
        assert client.get("/orders/ord-000001/shipments").json() == [ham_shipment()]

    def test_post_shipment_promises_delivery_after_a_holiday(self, client: TestClient) -> None:
        holiday = client.post("/shipping/holidays", json={"day": "2026-03-04", "name": "Local holiday"})
        assert holiday.status_code == 201

        response = ship(client, "HAM")

        assert response.status_code == 201
        assert (response.json()["dispatch_date"], response.json()["promised_date"]) == ("2026-03-02", "2026-03-09")

    def test_get_shipping_plan_serves_the_rest_from_the_warehouse_that_covers_most_of_it(
        self, client: TestClient
    ) -> None:
        assert client.post("/warehouses", json={"code": "LEJ", "name": "Leipzig", "priority": 3}).status_code == 201
        for sku in ("CHAIR-ASH-M", "LAMP-BRASS"):
            assert client.post("/warehouses/LEJ/stock", json={"sku": sku, "quantity": 2}).status_code == 200
        dispatch = {"hub_code": "H-LEJ", "time_zone": "Europe/Berlin", "cutoff": "15:00"}
        assert client.put("/warehouses/LEJ/dispatch", json=dispatch).status_code == 200
        items = [{"sku": "CHAIR-ASH-M", "quantity": 6}, {"sku": "LAMP-BRASS", "quantity": 3}]
        order = {"items": items, "currency": "EUR", "destination": "DE-SOUTH"}
        assert client.post("/orders", json=order).status_code == 201

        response = client.get("/orders/ord-000002/shipping-plan")

        assert response.status_code == 200
        assert [(plan["warehouse_code"], plan["items"], plan["cost"]) for plan in response.json()] == [
            ("BER", [{"sku": "LAMP-BRASS", "quantity": 3}], money("14.40")),
            ("HAM", [{"sku": "CHAIR-ASH-M", "quantity": 6}], money("45.30")),
        ]

    def test_post_shipment_moves_the_order_to_partially_shipped_and_shows_shipped_parts(
        self, client: TestClient
    ) -> None:
        ship(client, "HAM")

        order = client.get("/orders/ord-000001").json()
        assert (order["status"], order["allowed_actions"]) == (
            "PARTIALLY_SHIPPED",
            ["SHIP_PARTIALLY", "SHIP", "CANCEL"],
        )
        assert [line["parts"] for line in order["lines"]] == [
            [{"sku": "CHAIR-OAK-L", "quantity": 2, "shipped": 2}, {"sku": "LAMP-BRASS", "quantity": 1, "shipped": 1}],
            [{"sku": "LAMP-BRASS", "quantity": 9, "shipped": 8}],
        ]

    def test_post_shipment_returns_409_when_the_warehouse_has_shipped_already(self, client: TestClient) -> None:
        ship(client, "HAM")

        response = ship(client, "HAM")

        assert (response.status_code, response.json()["error"]) == (409, "nothing_to_ship")

    def test_post_shipment_returns_409_when_the_order_is_not_paid(self, client: TestClient) -> None:
        body = {"items": [{"sku": "LAMP-BRASS", "quantity": 1}], "currency": "EUR", "destination": "DE-EAST"}
        client.post("/orders", json=body)

        response = ship(client, "BER", order_id="ord-000002")

        assert (response.status_code, response.json()["error"]) == (409, "invalid_order_transition")

    def test_get_shipment_returns_404_when_shipment_is_unknown(self, client: TestClient) -> None:
        response = client.get("/shipments/shp-000404")

        assert (response.status_code, response.json()["error"]) == (404, "shipment_not_found")

    def test_post_deliver_marks_parcel_delivered_and_the_order_once_every_parcel_is_in(
        self, client: TestClient, clock: FixedClock
    ) -> None:
        ship(client, "HAM")
        ship(client, "BER")
        clock.set(START + timedelta(days=3, hours=2, minutes=30))

        first = client.post("/shipments/shp-000001/deliver")
        assert client.get("/orders/ord-000001").json()["status"] == "SHIPPED"
        client.post("/shipments/shp-000002/deliver")

        assert first.status_code == 200
        assert first.json() == {**ham_shipment(), "status": "DELIVERED", "delivered_at": DELIVERED_AT}
        assert client.get("/orders/ord-000001").json()["status"] == "DELIVERED"

    def test_post_deliver_returns_409_when_parcel_was_delivered_already(self, client: TestClient) -> None:
        ship(client, "HAM")
        client.post("/shipments/shp-000001/deliver")

        response = client.post("/shipments/shp-000001/deliver")

        assert (response.status_code, response.json()["error"]) == (409, "invalid_shipment_state")
