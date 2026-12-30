import sqlite3
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from order_fulfillment.api.app import build_services, create_app
from order_fulfillment.domain.common import FixedClock, SequentialIdGenerator
from tests.services.inventory_support import outbox_types


@pytest.fixture
def client(connection: sqlite3.Connection, clock: FixedClock) -> TestClient:
    app = create_app(build_services(connection, clock, SequentialIdGenerator("res")))
    return TestClient(app)


@pytest.fixture
def stocked(client: TestClient) -> TestClient:
    for body in ({"code": "BER", "name": "Berlin", "priority": 1}, {"code": "HAM", "name": "Hamburg", "priority": 2}):
        assert client.post("/warehouses", json=body).status_code == 201
    for code, sku, quantity in (("BER", "CHAIR", 6), ("HAM", "CHAIR", 9), ("HAM", "TABLE", 4)):
        assert client.post(f"/warehouses/{code}/stock", json={"sku": sku, "quantity": quantity}).status_code == 200
    return client


def reserve(client: TestClient, order_ref: str, **quantities: int) -> dict[str, object]:
    body = {"order_ref": order_ref, "items": [{"sku": s, "quantity": q} for s, q in quantities.items()]}
    response = client.post("/reservations", json=body)
    assert response.status_code == 201, response.text
    result: dict[str, object] = response.json()
    return result


class TestWarehouseEndpoints:
    def test_post_warehouse_returns_201_and_warehouse_appears_in_list(self, client: TestClient) -> None:
        created = client.post("/warehouses", json={"code": "HAM", "name": "Hamburg", "priority": 3})
        client.post("/warehouses", json={"code": "BER", "name": "Berlin", "priority": 1})

        assert created.status_code == 201
        assert created.json() == {"code": "HAM", "name": "Hamburg", "priority": 3}
        assert client.get("/warehouses").json() == [
            {"code": "BER", "name": "Berlin", "priority": 1},
            {"code": "HAM", "name": "Hamburg", "priority": 3},
        ]

    def test_post_warehouse_returns_409_with_error_code_when_code_exists(self, stocked: TestClient) -> None:
        response = stocked.post("/warehouses", json={"code": "BER", "name": "Berlin 2", "priority": 5})

        assert response.status_code == 409
        assert response.json()["error"] == "duplicate_warehouse"

    def test_post_warehouse_returns_422_with_domain_code_when_priority_is_negative(self, client: TestClient) -> None:
        response = client.post("/warehouses", json={"code": "BER", "name": "Berlin", "priority": -2})

        assert response.status_code == 422
        assert response.json()["error"] == "invalid_warehouse"

    def test_post_stock_returns_new_level_with_available_units(self, stocked: TestClient) -> None:
        response = stocked.post("/warehouses/BER/stock", json={"sku": "CHAIR", "quantity": 5})

        assert response.status_code == 200
        assert response.json() == {
            "warehouse_code": "BER",
            "sku": "CHAIR",
            "on_hand": 11,
            "reserved": 0,
            "available": 11,
        }

    def test_post_stock_returns_404_when_warehouse_is_unknown(self, stocked: TestClient) -> None:
        response = stocked.post("/warehouses/FRA/stock", json={"sku": "CHAIR", "quantity": 5})

        assert response.status_code == 404
        assert response.json()["error"] == "unknown_warehouse"

    def test_post_stock_returns_422_when_quantity_is_not_positive(self, stocked: TestClient) -> None:
        response = stocked.post("/warehouses/BER/stock", json={"sku": "CHAIR", "quantity": 0})

        assert response.status_code == 422
        assert response.json()["error"] == "invalid_quantity"

    def test_get_stock_returns_levels_per_warehouse_and_total_available(self, stocked: TestClient) -> None:
        reserve(stocked, "ord-1", CHAIR=8)

        response = stocked.get("/stock/CHAIR")

        assert response.status_code == 200
        assert response.json() == {
            "sku": "CHAIR",
            "total_available": 7,
            "levels": [
                {"warehouse_code": "BER", "sku": "CHAIR", "on_hand": 6, "reserved": 0, "available": 6},
                {"warehouse_code": "HAM", "sku": "CHAIR", "on_hand": 9, "reserved": 8, "available": 1},
            ],
        }

    def test_get_stock_returns_empty_levels_for_sku_that_is_stocked_nowhere(self, stocked: TestClient) -> None:
        assert stocked.get("/stock/SOFA").json() == {"sku": "SOFA", "total_available": 0, "levels": []}


class TestReservationEndpoints:
    def test_post_reservation_returns_201_with_lines_and_utc_timestamps(self, stocked: TestClient) -> None:
        body = reserve(stocked, "ord-4711", CHAIR=12, TABLE=2)

        assert body == {
            "id": "res-000001",
            "order_ref": "ord-4711",
            "status": "ACTIVE",
            "created_at": "2026-03-02T09:30:00Z",
            "expires_at": "2026-03-02T09:45:00Z",
            "lines": [
                {"sku": "CHAIR", "warehouse_code": "BER", "quantity": 3},
                {"sku": "CHAIR", "warehouse_code": "HAM", "quantity": 9},
                {"sku": "TABLE", "warehouse_code": "HAM", "quantity": 2},
            ],
        }

    def test_post_reservation_takes_units_from_lower_priority_value_when_two_warehouses_cover_everything(
        self, stocked: TestClient
    ) -> None:
        assert stocked.post("/warehouses", json={"code": "AUG", "name": "Augsburg", "priority": 3}).status_code == 201
        assert stocked.post("/warehouses/AUG/stock", json={"sku": "CHAIR", "quantity": 7}).status_code == 200

        body = reserve(stocked, "ord-1", CHAIR=5)

        assert body["lines"] == [{"sku": "CHAIR", "warehouse_code": "BER", "quantity": 5}]
        assert [(lv["warehouse_code"], lv["available"]) for lv in stocked.get("/stock/CHAIR").json()["levels"]] == [
            ("AUG", 7),
            ("BER", 1),
            ("HAM", 9),
        ]

    def test_post_reservation_returns_409_with_details_when_stock_is_insufficient(self, stocked: TestClient) -> None:
        response = stocked.post(
            "/reservations", json={"order_ref": "ord-1", "items": [{"sku": "TABLE", "quantity": 5}]}
        )

        assert response.status_code == 409
        assert response.json() == {
            "error": "insufficient_stock",
            "message": "requested 5 of 'TABLE', but only 4 available",
        }

    @pytest.mark.parametrize(
        ("items", "error"),
        [
            ([], "invalid_reservation_request"),
            ([{"sku": "CHAIR", "quantity": 2}, {"sku": "CHAIR", "quantity": 1}], "invalid_reservation_request"),
            ([{"sku": "chair", "quantity": 2}], "invalid_sku"),
            ([{"sku": "CHAIR", "quantity": -1}], "invalid_quantity"),
        ],
    )
    def test_post_reservation_returns_422_with_domain_error_when_items_are_invalid(
        self, stocked: TestClient, connection: sqlite3.Connection, items: list[dict[str, object]], error: str
    ) -> None:
        response = stocked.post("/reservations", json={"order_ref": "ord-1", "items": items})

        assert response.status_code == 422
        assert response.json()["error"] == error
        assert outbox_types(connection) == ["inventory.stock_received"] * 3

    def test_post_reservation_returns_422_when_body_has_wrong_types(self, stocked: TestClient) -> None:
        response = stocked.post(
            "/reservations", json={"order_ref": "ord-1", "items": [{"sku": "CHAIR", "quantity": "2"}]}
        )

        assert response.status_code == 422

    def test_get_reservation_returns_stored_reservation_or_404(self, stocked: TestClient) -> None:
        created = reserve(stocked, "ord-1", TABLE=3)

        found = stocked.get(f"/reservations/{created['id']}")
        missing = stocked.get("/reservations/res-999999")

        assert found.status_code == 200
        assert found.json() == created
        assert missing.status_code == 404
        assert missing.json()["error"] == "reservation_not_found"

    def test_release_returns_released_reservation_and_frees_stock(self, stocked: TestClient) -> None:
        created = reserve(stocked, "ord-1", TABLE=3)

        response = stocked.post(f"/reservations/{created['id']}/release")

        assert response.status_code == 200
        assert response.json()["status"] == "RELEASED"
        assert stocked.get("/stock/TABLE").json()["total_available"] == 4

    def test_release_returns_409_when_reservation_was_already_released(self, stocked: TestClient) -> None:
        created = reserve(stocked, "ord-1", TABLE=3)
        stocked.post(f"/reservations/{created['id']}/release")

        response = stocked.post(f"/reservations/{created['id']}/release")

        assert response.status_code == 409
        assert response.json()["error"] == "invalid_reservation_state"

    def test_fulfill_returns_fulfilled_reservation_and_reduces_on_hand(self, stocked: TestClient) -> None:
        created = reserve(stocked, "ord-1", TABLE=3)

        response = stocked.post(f"/reservations/{created['id']}/fulfill")

        assert response.status_code == 200
        assert response.json()["status"] == "FULFILLED"
        assert stocked.get("/stock/TABLE").json()["levels"][0]["on_hand"] == 1

    def test_fulfill_returns_409_reservation_expired_after_ttl(self, stocked: TestClient, clock: FixedClock) -> None:
        created = reserve(stocked, "ord-1", TABLE=3)
        clock.advance(timedelta(minutes=15))

        response = stocked.post(f"/reservations/{created['id']}/fulfill")

        assert response.status_code == 409
        assert response.json()["error"] == "reservation_expired"

    def test_expire_endpoint_lists_ids_of_expired_reservations(self, stocked: TestClient, clock: FixedClock) -> None:
        first = reserve(stocked, "ord-1", TABLE=3)
        clock.advance(timedelta(minutes=10))
        reserve(stocked, "ord-2", CHAIR=2)
        clock.advance(timedelta(minutes=5))

        response = stocked.post("/reservations/expire")

        assert response.status_code == 200
        assert response.json() == {"expired": [first["id"]]}
        assert stocked.get(f"/reservations/{first['id']}").json()["status"] == "EXPIRED"
