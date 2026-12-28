import sqlite3
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from order_fulfillment.api.app import build_services, create_app
from order_fulfillment.domain.common import DomainEvent, FixedClock, SequentialIdGenerator
from order_fulfillment.persistence.database import transaction
from order_fulfillment.persistence.outbox import OutboxRepository
from tests.conftest import START
from tests.services.orders_support import order_shop


@pytest.fixture
def client(connection: sqlite3.Connection, clock: FixedClock) -> TestClient:
    order_shop(connection, clock)
    test_client = TestClient(create_app(build_services(connection, clock, SequentialIdGenerator("res"))))
    items = [{"sku": "CHAIR-OAK-L", "quantity": 3}, {"sku": "LAMP-BRASS", "quantity": 2}]
    assert (
        test_client.post("/orders", json={"items": items, "currency": "EUR", "destination": "DE-EAST"}).status_code
        == 201
    )
    assert test_client.post("/admin/outbox/dispatch").status_code == 200
    clock.set(START + timedelta(minutes=5))
    return test_client


def add_event_for_unknown_order(connection: sqlite3.Connection) -> int:
    """An expiry event for an order that does not exist, so cancelling the order fails with a domain error."""
    with transaction(connection):
        return OutboxRepository(connection).append(
            DomainEvent("inventory.reservation_expired", "res-000404", START, {"order_ref": "ord-000404"})
        )


def test_post_dispatch_refunds_a_cancelled_paid_order_and_reports_what_it_did(client: TestClient) -> None:
    payment = client.post(
        "/orders/ord-000001/payments", json={"payment_token": "tok_visa"}, headers={"Idempotency-Key": "key-1"}
    )
    assert payment.status_code == 201
    client.post("/orders/ord-000001/cancel")

    response = client.post("/admin/outbox/dispatch")

    assert response.status_code == 200
    assert response.json() == {"dispatched": 6, "retrying": 0, "dead": 0, "deferred": 0}
    refunded = client.get("/payments/pay-000001").json()
    assert (refunded["status"], refunded["refunded"]) == ("REFUNDED", {"amount": "205.75", "currency": "EUR"})


def test_post_dispatch_reports_nothing_when_outbox_is_empty(client: TestClient) -> None:
    assert client.post("/admin/outbox/dispatch").json() == {"dispatched": 0, "retrying": 0, "dead": 0, "deferred": 0}


def test_get_dead_lists_entries_that_failed_for_good(client: TestClient, connection: sqlite3.Connection) -> None:
    entry_id = add_event_for_unknown_order(connection)

    assert client.post("/admin/outbox/dispatch").json()["dead"] == 1
    response = client.get("/admin/outbox/dead")

    assert response.status_code == 200
    assert response.json() == [
        {
            "id": entry_id,
            "event_type": "inventory.reservation_expired",
            "aggregate_id": "res-000404",
            "occurred_at": "2026-03-02T09:30:00Z",
            "attempts": 1,
            "last_error": "orders.cancel_unpaid_order: OrderNotFoundError: order 'ord-000404' does not exist",
            "next_attempt_at": None,
            "dead_at": "2026-03-02T09:35:00Z",
        }
    ]


def test_post_requeue_makes_dead_entry_due_again(client: TestClient, connection: sqlite3.Connection) -> None:
    entry_id = add_event_for_unknown_order(connection)
    client.post("/admin/outbox/dispatch")

    response = client.post(f"/admin/outbox/{entry_id}/requeue")

    assert response.status_code == 200
    body = response.json()
    assert (body["id"], body["attempts"], body["dead_at"]) == (entry_id, 0, None)
    assert client.get("/admin/outbox/dead").json() == []


def test_post_requeue_returns_404_when_entry_is_unknown(client: TestClient) -> None:
    response = client.post("/admin/outbox/999/requeue")

    assert (response.status_code, response.json()["error"]) == (404, "outbox_entry_not_found")


def test_post_requeue_returns_409_when_entry_is_not_dead(client: TestClient, connection: sqlite3.Connection) -> None:
    entry_id = add_event_for_unknown_order(connection)

    response = client.post(f"/admin/outbox/{entry_id}/requeue")

    assert (response.status_code, response.json()["error"]) == (409, "outbox_entry_not_dead")
