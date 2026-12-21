import sqlite3

import pytest
from fastapi.testclient import TestClient

from order_fulfillment.api.app import build_services, create_app
from order_fulfillment.domain.common import FixedClock, SequentialIdGenerator
from tests.services.inventory_support import outbox_types

BOX = {"length_mm": 600, "width_mm": 450, "height_mm": 320}


@pytest.fixture
def client(connection: sqlite3.Connection, clock: FixedClock) -> TestClient:
    return TestClient(create_app(build_services(connection, clock, SequentialIdGenerator("res"))))


@pytest.fixture
def catalog(client: TestClient) -> TestClient:
    for body in (
        {"code": "HOME", "name": "Home"},
        {"code": "CHAIRS", "name": "Chairs", "parent_code": "HOME"},
    ):
        assert client.post("/categories", json=body).status_code == 201
    for product in (
        {"code": "CHAIR", "name": "Chair", "category_code": "CHAIRS", "attribute_names": ["size", "color"]},
        {"code": "LAMP", "name": "Lamp", "category_code": "HOME"},
    ):
        assert client.post("/products", json=product).status_code == 201
    for code, variant in (
        ("CHAIR", {"sku": "CHAIR-OAK-L", "attributes": {"color": "oak", "size": "L"}, "weight_grams": 7400}),
        ("LAMP", {"sku": "LAMP-BRASS", "weight_grams": 900}),
    ):
        response = client.post(f"/products/{code}/variants", json={**variant, "dimensions": BOX})
        assert response.status_code == 201, response.text
    pair = {
        "sku": "SET-PAIR",
        "name": "Pair",
        "category_code": "CHAIRS",
        "components": [{"sku": "CHAIR-OAK-L", "quantity": 2}, {"sku": "LAMP-BRASS", "quantity": 1}],
    }
    assert client.post("/bundles", json=pair).status_code == 201
    return client


class TestCategoryEndpoints:
    def test_post_category_returns_201_and_get_returns_path_from_root(self, catalog: TestClient) -> None:
        created = catalog.post("/categories", json={"code": "STOOLS", "name": "Stools", "parent_code": "CHAIRS"})

        assert created.status_code == 201
        assert created.json() == {"code": "STOOLS", "name": "Stools", "parent_code": "CHAIRS"}
        assert catalog.get("/categories/STOOLS").json() == {
            "code": "STOOLS",
            "name": "Stools",
            "parent_code": "CHAIRS",
            "path": ["HOME", "CHAIRS", "STOOLS"],
        }

    def test_get_categories_lists_all_by_code(self, catalog: TestClient) -> None:
        assert catalog.get("/categories").json() == [
            {"code": "CHAIRS", "name": "Chairs", "parent_code": "HOME"},
            {"code": "HOME", "name": "Home", "parent_code": None},
        ]

    def test_post_category_returns_404_when_parent_is_unknown(self, client: TestClient) -> None:
        response = client.post("/categories", json={"code": "CHAIRS", "name": "Chairs", "parent_code": "HOME"})

        assert response.status_code == 404
        assert response.json()["error"] == "unknown_category"

    def test_get_category_returns_404_when_code_is_unknown(self, catalog: TestClient) -> None:
        response = catalog.get("/categories/TOYS")

        assert response.status_code == 404
        assert response.json()["error"] == "unknown_category"


class TestProductEndpoints:
    def test_get_product_returns_product_with_variants(self, catalog: TestClient) -> None:
        response = catalog.get("/products/CHAIR")

        assert response.status_code == 200
        assert response.json() == {
            "code": "CHAIR",
            "name": "Chair",
            "category_code": "CHAIRS",
            "attribute_names": ["size", "color"],
            "variants": [
                {
                    "sku": "CHAIR-OAK-L",
                    "product_code": "CHAIR",
                    "attributes": {"size": "L", "color": "oak"},
                    "weight_grams": 7400,
                    "dimensions": BOX,
                    "active": True,
                }
            ],
        }

    def test_post_product_returns_409_when_code_exists(self, catalog: TestClient) -> None:
        response = catalog.post("/products", json={"code": "LAMP", "name": "Lamp 2", "category_code": "HOME"})

        assert response.status_code == 409
        assert response.json()["error"] == "duplicate_product"

    def test_post_variant_returns_409_when_attribute_combination_exists(self, catalog: TestClient) -> None:
        body = {"sku": "CHAIR-X", "attributes": {"size": "L", "color": "oak"}, "weight_grams": 7400, "dimensions": BOX}

        response = catalog.post("/products/CHAIR/variants", json=body)

        assert response.status_code == 409
        assert response.json()["error"] == "duplicate_variant"

    def test_post_variant_returns_422_with_domain_code_when_dimension_is_zero(self, catalog: TestClient) -> None:
        body = {
            "sku": "CHAIR-ASH-S",
            "attributes": {"size": "S", "color": "ash"},
            "weight_grams": 6000,
            "dimensions": {**BOX, "height_mm": 0},
        }

        response = catalog.post("/products/CHAIR/variants", json=body)

        assert response.status_code == 422
        assert response.json()["error"] == "invalid_variant"

    def test_get_variant_returns_404_for_bundle_sku(self, catalog: TestClient) -> None:
        response = catalog.get("/variants/SET-PAIR")

        assert response.status_code == 404
        assert response.json()["error"] == "unknown_item"


class TestBundleEndpoints:
    def test_post_bundle_returns_contents_and_sellable_flag(self, catalog: TestClient) -> None:
        body = {
            "sku": "SET-ROOM",
            "name": "Room",
            "category_code": "HOME",
            "components": [{"sku": "SET-PAIR", "quantity": 3}, {"sku": "LAMP-BRASS", "quantity": 2}],
        }

        response = catalog.post("/bundles", json=body)

        assert response.status_code == 201
        assert response.json() == {
            "sku": "SET-ROOM",
            "name": "Room",
            "category_code": "HOME",
            "active": True,
            "components": [{"sku": "SET-PAIR", "quantity": 3}, {"sku": "LAMP-BRASS", "quantity": 2}],
            "sellable": True,
            "contents": [{"sku": "CHAIR-OAK-L", "quantity": 6}, {"sku": "LAMP-BRASS", "quantity": 5}],
        }

    def test_put_components_returns_409_with_bundle_cycle_when_bundle_would_contain_itself(
        self, catalog: TestClient
    ) -> None:
        catalog.post(
            "/bundles",
            json={
                "sku": "SET-ROOM",
                "name": "Room",
                "category_code": "HOME",
                "components": [{"sku": "SET-PAIR", "quantity": 1}],
            },
        )

        response = catalog.put(
            "/bundles/SET-PAIR/components", json={"components": [{"sku": "SET-ROOM", "quantity": 1}]}
        )

        assert response.status_code == 409
        assert response.json()["error"] == "bundle_cycle"

    def test_put_components_returns_updated_contents(self, catalog: TestClient) -> None:
        response = catalog.put(
            "/bundles/SET-PAIR/components", json={"components": [{"sku": "LAMP-BRASS", "quantity": 4}]}
        )

        assert response.status_code == 200
        assert response.json()["contents"] == [{"sku": "LAMP-BRASS", "quantity": 4}]
        assert catalog.get("/bundles/SET-PAIR").json()["components"] == [{"sku": "LAMP-BRASS", "quantity": 4}]

    def test_post_bundle_returns_422_when_component_quantity_is_zero(self, catalog: TestClient) -> None:
        body = {
            "sku": "SET-X",
            "name": "X",
            "category_code": "HOME",
            "components": [{"sku": "LAMP-BRASS", "quantity": 0}],
        }

        response = catalog.post("/bundles", json=body)

        assert response.status_code == 422
        assert response.json()["error"] == "invalid_bundle"


class TestDiscontinueAndExplode:
    def test_discontinue_variant_reports_affected_bundles_and_bundle_becomes_unsellable(
        self, catalog: TestClient, connection: sqlite3.Connection
    ) -> None:
        response = catalog.post("/items/LAMP-BRASS/discontinue")

        assert response.status_code == 200
        assert response.json() == {"sku": "LAMP-BRASS", "kind": "VARIANT", "affected_bundles": ["SET-PAIR"]}
        assert catalog.get("/bundles/SET-PAIR").json()["sellable"] is False
        assert catalog.get("/variants/LAMP-BRASS").json()["active"] is False
        assert outbox_types(connection)[-1] == "catalog.item_discontinued"

    def test_discontinue_returns_409_when_item_is_already_discontinued(self, catalog: TestClient) -> None:
        catalog.post("/items/SET-PAIR/discontinue")

        response = catalog.post("/items/SET-PAIR/discontinue")

        assert response.status_code == 409
        assert response.json()["error"] == "item_discontinued"

    def test_explode_returns_variant_quantities_summed_over_bundles_and_single_items(self, catalog: TestClient) -> None:
        body = {"items": [{"sku": "SET-PAIR", "quantity": 3}, {"sku": "LAMP-BRASS", "quantity": 3}]}

        response = catalog.post("/items/explode", json=body)

        assert response.status_code == 200
        assert response.json() == {
            "items": [{"sku": "CHAIR-OAK-L", "quantity": 6}, {"sku": "LAMP-BRASS", "quantity": 6}]
        }

    def test_explode_returns_409_when_an_item_is_not_sellable(self, catalog: TestClient) -> None:
        catalog.post("/items/CHAIR-OAK-L/discontinue")

        response = catalog.post("/items/explode", json={"items": [{"sku": "SET-PAIR", "quantity": 1}]})

        assert response.status_code == 409
        assert response.json()["error"] == "item_not_sellable"

    def test_explode_returns_422_when_a_sku_is_repeated(self, catalog: TestClient) -> None:
        body = {"items": [{"sku": "LAMP-BRASS", "quantity": 2}, {"sku": "LAMP-BRASS", "quantity": 3}]}

        response = catalog.post("/items/explode", json=body)

        assert response.status_code == 422
        assert response.json()["error"] == "invalid_item_request"

    def test_explode_returns_404_when_sku_is_unknown(self, catalog: TestClient) -> None:
        response = catalog.post("/items/explode", json={"items": [{"sku": "SOFA-1", "quantity": 1}]})

        assert response.status_code == 404
        assert response.json()["error"] == "unknown_item"
