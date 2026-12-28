from datetime import UTC, datetime, timedelta

from order_fulfillment.domain.inventory import Reservation, ReservationLine, StockLevel
from order_fulfillment.domain.inventory import events as inventory_events

NOW = datetime(2026, 3, 2, 9, 30, tzinfo=UTC)
LATER = NOW + timedelta(minutes=4)
LINES_PAYLOAD = [
    {"sku": "CHAIR", "warehouse_code": "BER", "quantity": 3},
    {"sku": "TABLE", "warehouse_code": "HAM", "quantity": 2},
]


def reservation() -> Reservation:
    lines = [ReservationLine("CHAIR", "BER", 3), ReservationLine("TABLE", "HAM", 2)]
    return Reservation.create("res-000004", "ord-81", lines, NOW, timedelta(minutes=15))


def test_stock_received_event_describes_receipt_and_new_on_hand() -> None:
    event = inventory_events.stock_received(StockLevel("BER", "CHAIR", on_hand=19, reserved=6), 7, LATER)

    assert event.event_type == "inventory.stock_received"
    assert event.aggregate_id == "BER/CHAIR"
    assert event.occurred_at == LATER
    assert event.payload == {"warehouse_code": "BER", "sku": "CHAIR", "quantity": 7, "on_hand": 19}


def test_stock_reserved_event_occurs_at_creation_and_includes_lines_and_expiry() -> None:
    event = inventory_events.stock_reserved(reservation())

    assert event.event_type == "inventory.stock_reserved"
    assert event.aggregate_id == "res-000004"
    assert event.occurred_at == NOW
    assert event.payload == {
        "reservation_id": "res-000004",
        "order_ref": "ord-81",
        "expires_at": "2026-03-02T09:45:00+00:00",
        "lines": LINES_PAYLOAD,
    }


def test_reservation_follow_up_events_have_distinct_types_and_given_time() -> None:
    ended = reservation()
    events = [
        inventory_events.reservation_confirmed(ended, LATER),
        inventory_events.reservation_released(ended, LATER),
        inventory_events.reservation_expired(ended, LATER),
        inventory_events.reservation_fulfilled(ended.fulfill(NOW), ended.lines, LATER),
    ]

    assert [event.event_type for event in events] == [
        "inventory.reservation_confirmed",
        "inventory.reservation_released",
        "inventory.reservation_expired",
        "inventory.reservation_fulfilled",
    ]
    for event in events:
        assert event.aggregate_id == "res-000004"
        assert event.occurred_at == LATER
        assert event.payload == {"reservation_id": "res-000004", "order_ref": "ord-81", "lines": LINES_PAYLOAD}


def test_reservation_fulfilled_is_partial_and_lists_only_the_leaving_lines_while_lines_stay_open() -> None:
    current = reservation().confirm(NOW)
    partial = current.fulfill_warehouse("BER", LATER)

    event = inventory_events.reservation_fulfilled(partial, current.open_lines_in("BER"), LATER)

    assert (event.event_type, event.aggregate_id, event.occurred_at) == (
        "inventory.reservation_partially_fulfilled",
        "res-000004",
        LATER,
    )
    assert event.payload == {
        "reservation_id": "res-000004",
        "order_ref": "ord-81",
        "lines": [{"sku": "CHAIR", "warehouse_code": "BER", "quantity": 3}],
    }


def test_reservation_fulfilled_is_final_once_the_last_open_lines_leave() -> None:
    partial = reservation().confirm(NOW).fulfill_warehouse("BER", LATER)

    event = inventory_events.reservation_fulfilled(
        partial.fulfill_warehouse("HAM", LATER), partial.open_lines_in("HAM"), LATER
    )

    assert event.event_type == "inventory.reservation_fulfilled"
    assert event.payload["lines"] == [{"sku": "TABLE", "warehouse_code": "HAM", "quantity": 2}]


def test_reservation_released_lists_only_the_lines_that_had_not_left_their_warehouse() -> None:
    released = reservation().confirm(NOW).fulfill_warehouse("BER", LATER).release()

    event = inventory_events.reservation_released(released, LATER)

    assert event.payload["lines"] == [{"sku": "TABLE", "warehouse_code": "HAM", "quantity": 2}]
