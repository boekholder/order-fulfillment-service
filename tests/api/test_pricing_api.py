import sqlite3
from typing import Any

import pytest
from fastapi.testclient import TestClient

from order_fulfillment.api.app import build_services, create_app
from order_fulfillment.api.money import InvalidAmountError, MoneyModel
from order_fulfillment.domain.common import FixedClock, Money, SequentialIdGenerator
from tests.services.catalog_support import catalog_service

SINCE = "2026-01-01T00:00:00Z"


@pytest.fixture
def client(connection: sqlite3.Connection, clock: FixedClock) -> TestClient:
    catalog_service(connection, clock)
    return TestClient(create_app(build_services(connection, clock, SequentialIdGenerator("res"))))


@pytest.fixture
def priced(client: TestClient) -> TestClient:
    body = {"code": "BASE", "name": "Standard", "currency": "EUR", "priority": 5, "valid_from": SINCE}
    assert client.post("/price-lists", json=body).status_code == 201
    for sku, amount in (("CHAIR-OAK-L", "49.90"), ("CHAIR-ASH-M", "37.25"), ("LAMP-BRASS", "12.90")):
        response = client.put(f"/price-lists/BASE/prices/{sku}", json={"unit_price": money(amount)})
        assert response.status_code == 200, response.text
    for category, rate in (("HOME", 1900), ("LIGHT", 700)):
        assert client.put(f"/tax-rates/{category}", json={"rate_bp": rate}).status_code == 200
    return client


def money(amount: str, currency: str = "EUR") -> dict[str, str]:
    return {"amount": amount, "currency": currency}


def quote(client: TestClient, **body: Any) -> dict[str, Any]:
    response = client.post("/quotes", json=body)
    assert response.status_code == 200, response.text
    result: dict[str, Any] = response.json()
    return result


class TestMoneyModel:
    @pytest.mark.parametrize(
        ("amount", "cents"),
        [("12.30", 1230), ("12.3", 1230), ("1.15", 115), ("0.29", 29), ("1000", 100000), ("-4.05", -405)],
    )
    def test_to_money_converts_decimal_string_to_exact_cents(self, amount: str, cents: int) -> None:
        assert MoneyModel(amount=amount, currency="EUR").to_money() == Money(cents, "EUR")

    @pytest.mark.parametrize(("amount", "currency"), [("12.345", "EUR"), ("12,30", "EUR"), ("", "EUR"), ("1", "eur")])
    def test_to_money_raises_invalid_amount_when_amount_or_currency_is_malformed(
        self, amount: str, currency: str
    ) -> None:
        with pytest.raises(InvalidAmountError):
            MoneyModel(amount=amount, currency=currency).to_money()

    @pytest.mark.parametrize(("cents", "amount"), [(1230, "12.30"), (5, "0.05"), (0, "0.00"), (-405, "-4.05")])
    def test_of_formats_cents_with_two_decimal_places(self, cents: int, amount: str) -> None:
        assert MoneyModel.of(Money(cents, "USD")) == MoneyModel(amount=amount, currency="USD")


class TestPriceEndpoints:
    def test_post_price_list_returns_201_and_list_appears_in_listing(self, priced: TestClient) -> None:
        body = {
            "code": "SPRING",
            "name": "Spring",
            "currency": "EUR",
            "priority": 2,
            "valid_from": "2026-03-01T00:00:00Z",
            "valid_until": "2026-04-01T00:00:00Z",
        }

        response = priced.post("/price-lists", json=body)

        assert response.status_code == 201
        assert response.json() == {**body, "valid_from": "2026-03-01T00:00:00Z", "valid_until": "2026-04-01T00:00:00Z"}
        assert [entry["code"] for entry in priced.get("/price-lists").json()] == ["SPRING", "BASE"]

    def test_post_price_list_returns_422_with_domain_code_when_valid_from_has_no_time_zone(
        self, client: TestClient
    ) -> None:
        body = {"code": "BASE", "name": "Standard", "currency": "EUR", "priority": 5, "valid_from": "2026-01-01T00:00"}

        response = client.post("/price-lists", json=body)

        assert response.status_code == 422
        assert response.json()["error"] == "invalid_period"

    def test_put_price_returns_list_price_and_get_price_returns_it(self, priced: TestClient) -> None:
        response = priced.put("/price-lists/BASE/prices/CHAIR-OAK-L", json={"unit_price": money("1.15")})

        assert response.status_code == 200
        assert response.json() == {"sku": "CHAIR-OAK-L", "price_list_code": "BASE", "unit_price": money("1.15")}
        assert priced.get("/prices/CHAIR-OAK-L", params={"currency": "EUR"}).json() == {
            "sku": "CHAIR-OAK-L",
            "unit_price": money("1.15"),
        }

    @pytest.mark.parametrize(
        ("path", "unit_price", "status", "error"),
        [
            ("/price-lists/NOPE/prices/CHAIR-OAK-L", money("9.90"), 404, "unknown_price_list"),
            ("/price-lists/BASE/prices/CHAIR-NONE", money("9.90"), 404, "unknown_item"),
            ("/price-lists/BASE/prices/CHAIR-OAK-L", money("9.90", "USD"), 422, "currency_mismatch"),
            ("/price-lists/BASE/prices/CHAIR-OAK-L", money("9.999"), 422, "invalid_amount"),
            ("/price-lists/BASE/prices/CHAIR-OAK-L", money("-9.90"), 422, "invalid_price"),
        ],
    )
    def test_put_price_returns_error_code_and_keeps_price_when_request_is_rejected(
        self, priced: TestClient, path: str, unit_price: dict[str, str], status: int, error: str
    ) -> None:
        response = priced.put(path, json={"unit_price": unit_price})

        assert response.status_code == status
        assert response.json()["error"] == error
        assert priced.get("/prices/CHAIR-OAK-L", params={"currency": "EUR"}).json()["unit_price"] == money("49.90")

    def test_get_price_converts_with_exchange_rate_put_before(self, priced: TestClient) -> None:
        response = priced.put("/exchange-rates/EUR/USD", json={"rate": "1.0835"})

        assert response.json() == {"source": "EUR", "target": "USD", "rate": "1.0835"}
        assert priced.get("/prices/SET-PAIR", params={"currency": "USD"}).json()["unit_price"] == money("122.12", "USD")

    def test_get_price_returns_409_when_no_exchange_rate_exists(self, priced: TestClient) -> None:
        response = priced.get("/prices/CHAIR-OAK-L", params={"currency": "USD"})

        assert response.status_code == 409
        assert response.json()["error"] == "missing_exchange_rate"

    @pytest.mark.parametrize("rate", ["abc", "0", "-1.2"])
    def test_put_exchange_rate_returns_422_when_rate_is_not_a_positive_decimal(
        self, priced: TestClient, rate: str
    ) -> None:
        response = priced.put("/exchange-rates/EUR/USD", json={"rate": rate})

        assert response.status_code == 422
        assert response.json()["error"] == "invalid_exchange_rate"


class TestTaxEndpoints:
    def test_get_tax_rate_returns_rate_inherited_from_parent_category(self, priced: TestClient) -> None:
        assert priced.get("/tax-rates/CHAIRS").json() == {"category_code": "CHAIRS", "rate_bp": 1900}
        assert priced.get("/tax-rates/LIGHT").json() == {"category_code": "LIGHT", "rate_bp": 700}

    def test_put_tax_rate_returns_404_when_category_does_not_exist(self, priced: TestClient) -> None:
        response = priced.put("/tax-rates/GARDEN", json={"rate_bp": 700})

        assert response.status_code == 404
        assert response.json()["error"] == "unknown_category"


ORDER_RULE = {
    "code": "BIG",
    "name": "Big orders",
    "scope": "ORDER",
    "kind": "FIXED_AMOUNT",
    "amount": money("15.00"),
    "min_subtotal": money("150.00"),
    "priority": 3,
    "exclusive": True,
    "coupon_code": "BIG-26",
    "valid_from": SINCE,
}


class TestDiscountEndpoints:
    def test_post_discount_returns_201_and_get_returns_all_fields(self, priced: TestClient) -> None:
        created = priced.post("/discounts", json=ORDER_RULE)

        expected = {
            **ORDER_RULE,
            "target": None,
            "percent_bp": None,
            "min_quantity": 1,
            "valid_until": None,
            "valid_from": "2026-01-01T00:00:00Z",
        }
        assert created.status_code == 201
        assert created.json() == expected
        assert priced.get("/discounts/BIG").json() == expected

    def test_post_discount_keeps_target_percentage_minimum_quantity_and_end_of_an_item_rule(
        self, priced: TestClient
    ) -> None:
        body = {
            "code": "OAK-3",
            "name": "Three oak chairs",
            "scope": "ITEM",
            "kind": "PERCENTAGE",
            "target": "CHAIR-OAK-L",
            "percent_bp": 1250,
            "min_quantity": 3,
            "priority": 2,
            "valid_from": SINCE,
            "valid_until": "2026-06-30T22:00:00Z",
        }

        created = priced.post("/discounts", json=body)

        expected = {**body, "amount": None, "exclusive": False, "min_subtotal": None, "coupon_code": None}
        assert created.status_code == 201
        assert created.json() == expected
        assert priced.get("/discounts/OAK-3").json() == expected

    def test_post_discount_accepts_one_hundred_percent(self, priced: TestClient) -> None:
        body = {
            "code": "LAMP-FREE",
            "name": "Free lamp",
            "scope": "ITEM",
            "kind": "PERCENTAGE",
            "target": "LAMP-BRASS",
            "percent_bp": 10000,
            "valid_from": SINCE,
        }

        created = priced.post("/discounts", json=body)

        assert (created.status_code, created.json()["percent_bp"]) == (201, 10000)
        line = quote(priced, items=[{"sku": "LAMP-BRASS", "quantity": 2}], currency="EUR")["lines"][0]
        assert (line["subtotal"], line["net"], line["tax"], line["gross"]) == (
            money("25.80"),
            money("0.00"),
            money("0.00"),
            money("0.00"),
        )

    def test_post_discount_returns_409_when_code_exists(self, priced: TestClient) -> None:
        priced.post("/discounts", json=ORDER_RULE)

        response = priced.post("/discounts", json={**ORDER_RULE, "coupon_code": None})

        assert response.status_code == 409
        assert response.json()["error"] == "duplicate_discount"

    def test_post_discount_returns_422_with_domain_code_when_rule_is_inconsistent(self, priced: TestClient) -> None:
        response = priced.post("/discounts", json={**ORDER_RULE, "target": "CHAIRS"})

        assert response.status_code == 422
        assert response.json()["error"] == "invalid_discount"

    def test_get_discount_returns_404_when_code_is_unknown(self, priced: TestClient) -> None:
        response = priced.get("/discounts/NOPE")

        assert response.status_code == 404
        assert response.json()["error"] == "unknown_discount"


class TestQuoteEndpoint:
    def test_post_quote_returns_lines_totals_and_taxes(self, priced: TestClient) -> None:
        priced.post(
            "/discounts",
            json={
                "code": "CHAIRS",
                "name": "Chairs",
                "scope": "CATEGORY",
                "kind": "PERCENTAGE",
                "target": "CHAIRS",
                "percent_bp": 1000,
                "valid_from": SINCE,
            },
        )

        result = quote(
            priced,
            currency="EUR",
            items=[{"sku": "CHAIR-OAK-L", "quantity": 3}, {"sku": "LAMP-BRASS", "quantity": 2}],
        )

        assert result["lines"] == [
            {
                "sku": "CHAIR-OAK-L",
                "quantity": 3,
                "unit_price": money("49.90"),
                "subtotal": money("149.70"),
                "discounts": [{"rule_code": "CHAIRS", "amount": money("14.97")}],
                "order_discount": money("0.00"),
                "net": money("134.73"),
                "tax_rate_bp": 1900,
                "tax": money("25.60"),
                "gross": money("160.33"),
            },
            {
                "sku": "LAMP-BRASS",
                "quantity": 2,
                "unit_price": money("12.90"),
                "subtotal": money("25.80"),
                "discounts": [],
                "order_discount": money("0.00"),
                "net": money("25.80"),
                "tax_rate_bp": 700,
                "tax": money("1.81"),
                "gross": money("27.61"),
            },
        ]
        assert result["totals"] == {
            "subtotal": money("175.50"),
            "discount": money("14.97"),
            "net": money("160.53"),
            "tax": money("27.41"),
            "gross": money("187.94"),
        }
        assert result["taxes"] == [
            {"rate_bp": 700, "net": money("25.80"), "tax": money("1.81")},
            {"rate_bp": 1900, "net": money("134.73"), "tax": money("25.60")},
        ]
        assert (result["currency"], result["coupon_code"], result["order_discounts"]) == ("EUR", None, [])
        assert result["priced_at"] == "2026-03-02T09:30:00Z"

    def test_post_quote_applies_coupon_order_discount_and_splits_it_across_lines(self, priced: TestClient) -> None:
        priced.post("/discounts", json=ORDER_RULE)

        result = quote(
            priced,
            currency="EUR",
            coupon_code="BIG-26",
            items=[{"sku": "CHAIR-OAK-L", "quantity": 3}, {"sku": "LAMP-BRASS", "quantity": 1}],
        )

        assert result["coupon_code"] == "BIG-26"
        assert result["order_discounts"] == [{"rule_code": "BIG", "amount": money("15.00")}]
        assert [line["order_discount"] for line in result["lines"]] == [money("13.81"), money("1.19")]
        assert result["totals"]["net"] == money("147.60")

    @pytest.mark.parametrize(
        ("body", "status", "error"),
        [
            ({"currency": "EUR", "items": [{"sku": "CHAIR-NONE", "quantity": 1}]}, 404, "unknown_item"),
            ({"currency": "EUR", "items": []}, 422, "invalid_item_request"),
            ({"currency": "eur", "items": [{"sku": "CHAIR-OAK-L", "quantity": 1}]}, 422, "invalid_quote_request"),
            (
                {"currency": "EUR", "coupon_code": "NOPE", "items": [{"sku": "CHAIR-OAK-L", "quantity": 1}]},
                404,
                "unknown_coupon",
            ),
            ({"currency": "USD", "items": [{"sku": "CHAIR-OAK-L", "quantity": 1}]}, 409, "missing_exchange_rate"),
        ],
    )
    def test_post_quote_returns_error_code_when_quote_cannot_be_made(
        self, priced: TestClient, body: dict[str, Any], status: int, error: str
    ) -> None:
        response = priced.post("/quotes", json=body)

        assert response.status_code == status
        assert response.json()["error"] == error
