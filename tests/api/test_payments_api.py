import sqlite3
from datetime import timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient

from order_fulfillment.api.app import build_services, create_app
from order_fulfillment.domain.common import FixedClock, SequentialIdGenerator
from tests.conftest import START
from tests.services.orders_support import order_shop

PAID_AT = "2026-03-02T09:35:00Z"
REFUNDED_AT = "2026-03-03T14:00:00Z"


@pytest.fixture
def client(connection: sqlite3.Connection, clock: FixedClock) -> TestClient:
    order_shop(connection, clock)
    test_client = TestClient(create_app(build_services(connection, clock, SequentialIdGenerator("res"))))
    items = [{"sku": "CHAIR-OAK-L", "quantity": 3}, {"sku": "LAMP-BRASS", "quantity": 2}]
    response = test_client.post("/orders", json={"items": items, "currency": "EUR", "destination": "DE-EAST"})
    assert response.status_code == 201, response.text
    clock.set(START + timedelta(minutes=5))
    return test_client


def money(amount: str) -> dict[str, str]:
    return {"amount": amount, "currency": "EUR"}


def capture(client: TestClient, order_id: str = "ord-000001", token: str = "tok_visa", key: str = "key-1") -> Any:
    return client.post(f"/orders/{order_id}/payments", json={"payment_token": token}, headers={"Idempotency-Key": key})


def refund(client: TestClient, amount: dict[str, str], reason: str = "GOODWILL", key: str = "key-r1") -> Any:
    return client.post(
        "/payments/pay-000001/refunds", json={"amount": amount, "reason": reason}, headers={"Idempotency-Key": key}
    )


def captured_body() -> dict[str, Any]:
    return {
        "id": "pay-000001",
        "order_id": "ord-000001",
        "status": "CAPTURED",
        "amount": money("205.75"),
        "refunded": money("0.00"),
        "refundable": money("205.75"),
        "gateway_reference": "ch-000001",
        "decline_reason": None,
        "created_at": PAID_AT,
        "updated_at": PAID_AT,
        "refunds": [],
    }


class TestCapture:
    def test_post_payment_returns_captured_payment_and_marks_order_paid(self, client: TestClient) -> None:
        response = capture(client)

        assert response.status_code == 201
        assert response.json() == captured_body()
        order = client.get("/orders/ord-000001").json()
        assert (order["status"], order["allowed_actions"]) == ("PAID", ["SHIP_PARTIALLY", "SHIP", "CANCEL"])

    def test_post_payment_returns_the_same_payment_when_request_is_repeated(self, client: TestClient) -> None:
        capture(client)

        response = capture(client)

        assert (response.status_code, response.json()) == (201, captured_body())
        assert len(client.get("/orders/ord-000001/payments").json()) == 1

    def test_post_payment_returns_402_and_cancels_order_when_payment_is_declined(self, client: TestClient) -> None:
        response = capture(client, token="tok_card_declined")

        assert response.status_code == 402
        assert response.json() == {
            "error": "payment_declined",
            "message": "payment 'pay-000001' for order 'ord-000001' was declined: card_declined",
        }
        order = client.get("/orders/ord-000001").json()
        assert (order["status"], order["cancellation_reason"]) == ("CANCELLED", "PAYMENT_DECLINED")
        declined = client.get("/payments/pay-000001").json()
        assert (declined["status"], declined["decline_reason"], declined["refundable"]) == (
            "DECLINED",
            "card_declined",
            money("0.00"),
        )

    def test_post_payment_returns_409_when_order_is_already_paid(self, client: TestClient) -> None:
        capture(client)

        response = capture(client, key="key-2")

        assert (response.status_code, response.json()["error"]) == (409, "invalid_order_transition")

    def test_post_payment_returns_409_when_key_was_used_for_another_order(self, client: TestClient) -> None:
        client.post(
            "/orders",
            json={"items": [{"sku": "LAMP-BRASS", "quantity": 1}], "currency": "EUR", "destination": "DE-EAST"},
        )
        capture(client)

        response = capture(client, order_id="ord-000002")

        assert (response.status_code, response.json()["error"]) == (409, "idempotency_key_reused")

    def test_post_payment_returns_409_when_reservation_has_run_out(self, client: TestClient, clock: FixedClock) -> None:
        clock.set(START + timedelta(minutes=15))

        response = capture(client)

        assert (response.status_code, response.json()["error"]) == (409, "order_reservation_expired")

    def test_post_payment_returns_404_when_order_is_unknown(self, client: TestClient) -> None:
        response = capture(client, order_id="ord-000404")

        assert (response.status_code, response.json()["error"]) == (404, "order_not_found")

    def test_post_payment_returns_422_when_idempotency_key_header_is_missing(self, client: TestClient) -> None:
        response = client.post("/orders/ord-000001/payments", json={"payment_token": "tok_visa"})

        assert response.status_code == 422
        assert client.get("/orders/ord-000001").json()["status"] == "PLACED"

    def test_post_payment_returns_422_when_idempotency_key_is_malformed(self, client: TestClient) -> None:
        response = capture(client, key="not a key")

        assert (response.status_code, response.json()["error"]) == (422, "invalid_payment_request")


class TestQueries:
    def test_get_payment_returns_404_when_payment_is_unknown(self, client: TestClient) -> None:
        response = client.get("/payments/pay-000404")

        assert (response.status_code, response.json()["error"]) == (404, "payment_not_found")

    def test_get_order_payments_lists_payments_of_the_order(self, client: TestClient) -> None:
        assert client.get("/orders/ord-000001/payments").json() == []
        capture(client)

        assert client.get("/orders/ord-000001/payments").json() == [captured_body()]

    def test_get_order_payments_returns_404_when_order_is_unknown(self, client: TestClient) -> None:
        response = client.get("/orders/ord-000404/payments")

        assert (response.status_code, response.json()["error"]) == (404, "order_not_found")


class TestRefund:
    @pytest.fixture(autouse=True)
    def paid(self, client: TestClient, clock: FixedClock) -> None:
        capture(client)
        clock.set(START + timedelta(days=1, hours=4, minutes=30))

    def test_post_refund_returns_payment_with_refund_split_over_lines(self, client: TestClient) -> None:
        response = refund(client, money("50.00"))

        assert response.status_code == 201
        body = response.json()
        assert (body["status"], body["refunded"], body["refundable"], body["updated_at"]) == (
            "PARTIALLY_REFUNDED",
            money("50.00"),
            money("155.75"),
            REFUNDED_AT,
        )
        assert body["refunds"] == [
            {
                "id": "rfd-000001",
                "amount": money("50.00"),
                "reason": "GOODWILL",
                "created_at": REFUNDED_AT,
                "lines": [{"line_no": 1, "amount": money("43.29")}, {"line_no": 2, "amount": money("6.71")}],
            }
        ]
        assert client.get("/payments/pay-000001").json() == body

    def test_post_refund_returns_the_same_payment_when_request_is_repeated(self, client: TestClient) -> None:
        first = refund(client, money("50.00")).json()

        response = refund(client, money("50.00"))

        assert (response.status_code, response.json()) == (201, first)

    def test_post_refund_returns_409_when_amount_exceeds_what_is_left(self, client: TestClient) -> None:
        response = refund(client, money("205.76"))

        assert (response.status_code, response.json()["error"]) == (409, "refund_exceeds_refundable")
        assert client.get("/payments/pay-000001").json()["refunds"] == []

    def test_post_refund_of_the_whole_rest_marks_payment_refunded(self, client: TestClient) -> None:
        refund(client, money("50.00"))

        response = refund(client, money("155.75"), key="key-r2")

        assert response.status_code == 201
        body = response.json()
        assert (body["status"], body["refunded"], body["refundable"]) == ("REFUNDED", money("205.75"), money("0.00"))
        assert [r["amount"] for r in body["refunds"]] == [money("50.00"), money("155.75")]

    def test_post_refund_refunds_exactly_the_amount_sent(self, client: TestClient) -> None:
        response = refund(client, money("0.29"))

        assert response.status_code == 201
        body = response.json()
        assert (body["refunded"], body["refundable"]) == (money("0.29"), money("205.46"))
        assert body["refunds"][0]["amount"] == money("0.29")

    def test_post_refund_returns_422_when_reason_is_unknown(self, client: TestClient) -> None:
        response = refund(client, money("10.00"), reason="BECAUSE")

        assert (response.status_code, response.json()["error"]) == (422, "invalid_payment_request")

    def test_post_refund_returns_422_when_amount_is_not_positive(self, client: TestClient) -> None:
        response = refund(client, money("0.00"))

        assert (response.status_code, response.json()["error"]) == (422, "invalid_payment_request")

    def test_post_refund_returns_422_when_currency_differs_from_payment(self, client: TestClient) -> None:
        response = refund(client, {"amount": "10.00", "currency": "USD"})

        assert (response.status_code, response.json()["error"]) == (422, "currency_mismatch")

    def test_post_refund_returns_409_when_key_was_used_for_a_different_amount(self, client: TestClient) -> None:
        refund(client, money("50.00"))

        response = refund(client, money("60.00"))

        assert (response.status_code, response.json()["error"]) == (409, "idempotency_key_reused")
