from datetime import UTC, datetime, timedelta

import pytest

from order_fulfillment.domain.inventory import (
    InvalidQuantityError,
    InvalidReservationRequestError,
    InvalidReservationStateError,
    InvalidSkuError,
    InvalidWarehouseError,
    RequestedItem,
    Reservation,
    ReservationExpiredError,
    ReservationLine,
    ReservationStatus,
    StockLevel,
    Warehouse,
    requested_quantities,
    require_positive_quantity,
    require_sku,
)

NOW = datetime(2026, 3, 2, 9, 30, tzinfo=UTC)
TTL = timedelta(minutes=15)
EXPIRES = NOW + TTL
LINES = (
    ReservationLine("CHAIR-OAK", "BER", 3),
    ReservationLine("CHAIR-OAK", "HAM", 4),
    ReservationLine("TABLE-ASH", "BER", 2),
)


def active_reservation() -> Reservation:
    return Reservation.create("res-000007", "ord-4711", LINES, NOW, TTL)


class TestValidation:
    @pytest.mark.parametrize("sku", ["CHAIR-OAK", "A", "9X-2"])
    def test_require_sku_returns_sku_when_it_is_uppercase_alphanumeric_with_dashes(self, sku: str) -> None:
        assert require_sku(sku) == sku

    @pytest.mark.parametrize("sku", ["", "chair", "-CHAIR", "CHAIR OAK", "CHAIR_OAK"])
    def test_require_sku_raises_invalid_sku_error_when_format_is_wrong(self, sku: str) -> None:
        with pytest.raises(InvalidSkuError):
            require_sku(sku)

    def test_require_positive_quantity_accepts_smallest_positive_quantity(self) -> None:
        assert require_positive_quantity(1) == 1

    @pytest.mark.parametrize("quantity", [0, -3, True, 2.0])
    def test_require_positive_quantity_raises_invalid_quantity_error_when_not_a_positive_int(
        self, quantity: object
    ) -> None:
        with pytest.raises(InvalidQuantityError):
            require_positive_quantity(quantity)  # type: ignore[arg-type]

    def test_warehouse_keeps_fields_when_valid_and_zero_priority_is_allowed(self) -> None:
        warehouse = Warehouse("BER-2", "Berlin Süd", 0)

        assert (warehouse.code, warehouse.name, warehouse.priority) == ("BER-2", "Berlin Süd", 0)

    @pytest.mark.parametrize(
        ("code", "name", "priority"),
        [("ber", "Berlin", 1), ("", "Berlin", 1), ("BER", "  ", 1), ("BER", "Berlin", -1), ("BER", "Berlin", True)],
    )
    def test_warehouse_raises_invalid_warehouse_error_when_a_field_is_invalid(
        self, code: str, name: str, priority: int
    ) -> None:
        with pytest.raises(InvalidWarehouseError):
            Warehouse(code, name, priority)

    def test_stock_level_available_is_on_hand_minus_reserved(self) -> None:
        assert StockLevel("BER", "CHAIR-OAK", on_hand=17, reserved=5).available == 12

    def test_requested_item_raises_when_sku_or_quantity_is_invalid(self) -> None:
        with pytest.raises(InvalidSkuError):
            RequestedItem("chair", 2)
        with pytest.raises(InvalidQuantityError):
            RequestedItem("CHAIR", 0)


class TestRequestedQuantities:
    def test_requested_quantities_maps_each_sku_to_its_quantity_when_skus_are_distinct(self) -> None:
        items = [RequestedItem("TABLE-ASH", 2), RequestedItem("CHAIR-OAK", 7)]

        assert requested_quantities(items) == {"TABLE-ASH": 2, "CHAIR-OAK": 7}

    def test_requested_quantities_rejects_request_when_sku_appears_twice(self) -> None:
        items = [RequestedItem("CHAIR-OAK", 2), RequestedItem("TABLE-ASH", 1), RequestedItem("CHAIR-OAK", 5)]

        with pytest.raises(InvalidReservationRequestError, match="CHAIR-OAK"):
            requested_quantities(items)

    def test_requested_quantities_rejects_request_when_it_has_no_items(self) -> None:
        with pytest.raises(InvalidReservationRequestError):
            requested_quantities([])


class TestReservationCreation:
    def test_create_returns_active_reservation_that_expires_after_ttl(self) -> None:
        reservation = active_reservation()

        assert reservation.id == "res-000007"
        assert reservation.order_ref == "ord-4711"
        assert reservation.status is ReservationStatus.ACTIVE
        assert reservation.lines == LINES
        assert reservation.created_at == NOW
        assert reservation.expires_at == datetime(2026, 3, 2, 9, 45, tzinfo=UTC)

    def test_create_rejects_reservation_when_order_ref_is_blank(self) -> None:
        with pytest.raises(InvalidReservationRequestError):
            Reservation.create("res-1", "  ", LINES, NOW, TTL)

    def test_create_rejects_reservation_when_it_has_no_lines(self) -> None:
        with pytest.raises(InvalidReservationRequestError):
            Reservation.create("res-1", "ord-1", [], NOW, TTL)

    def test_total_quantity_sums_lines_of_one_sku_across_warehouses(self) -> None:
        reservation = active_reservation()

        assert reservation.total_quantity("CHAIR-OAK") == 7
        assert reservation.total_quantity("TABLE-ASH") == 2
        assert reservation.total_quantity("LAMP") == 0


class TestReservationTransitions:
    def test_is_due_for_expiry_becomes_true_exactly_at_expires_at(self) -> None:
        reservation = active_reservation()

        assert not reservation.is_due_for_expiry(EXPIRES - timedelta(microseconds=1))
        assert reservation.is_due_for_expiry(EXPIRES)
        assert reservation.is_due_for_expiry(EXPIRES + timedelta(seconds=1))

    def test_is_due_for_expiry_is_false_when_reservation_is_no_longer_active(self) -> None:
        assert not active_reservation().release().is_due_for_expiry(EXPIRES + timedelta(hours=3))

    def test_release_marks_active_reservation_released_and_keeps_lines(self) -> None:
        released = active_reservation().release()

        assert released.status is ReservationStatus.RELEASED
        assert released.lines == LINES
        assert released.expires_at == EXPIRES

    def test_release_is_allowed_after_expiry_time_while_still_active(self) -> None:
        assert active_reservation().release().status is ReservationStatus.RELEASED

    def test_expire_marks_reservation_expired_when_expiry_time_is_reached(self) -> None:
        assert active_reservation().expire(EXPIRES).status is ReservationStatus.EXPIRED

    def test_expire_is_rejected_when_expiry_time_is_not_yet_reached(self) -> None:
        with pytest.raises(InvalidReservationStateError):
            active_reservation().expire(EXPIRES - timedelta(microseconds=1))

    def test_fulfill_marks_reservation_fulfilled_just_before_expiry(self) -> None:
        fulfilled = active_reservation().fulfill(EXPIRES - timedelta(microseconds=1))

        assert fulfilled.status is ReservationStatus.FULFILLED

    def test_fulfill_raises_reservation_expired_error_when_expiry_time_is_reached(self) -> None:
        with pytest.raises(ReservationExpiredError):
            active_reservation().fulfill(EXPIRES)

    def test_confirm_marks_reservation_confirmed_just_before_expiry(self) -> None:
        confirmed = active_reservation().confirm(EXPIRES - timedelta(microseconds=1))

        assert confirmed.status is ReservationStatus.CONFIRMED
        assert (confirmed.lines, confirmed.expires_at) == (LINES, EXPIRES)

    def test_confirm_raises_reservation_expired_error_when_expiry_time_is_reached(self) -> None:
        with pytest.raises(ReservationExpiredError) as raised:
            active_reservation().confirm(EXPIRES)

        assert raised.value.reservation_id == "res-000007"

    def test_confirmed_reservation_is_never_due_for_expiry(self) -> None:
        assert not active_reservation().confirm(NOW).is_due_for_expiry(EXPIRES + timedelta(days=60))

    def test_confirmed_reservation_cannot_expire_or_be_confirmed_again(self) -> None:
        confirmed = active_reservation().confirm(NOW)

        with pytest.raises(InvalidReservationStateError) as expire_error:
            confirmed.expire(EXPIRES + timedelta(days=1))
        with pytest.raises(InvalidReservationStateError):
            confirmed.confirm(NOW)

        assert (expire_error.value.status, expire_error.value.action) == ("CONFIRMED", "expire")

    def test_confirmed_reservation_can_be_fulfilled_long_after_the_reservation_time(self) -> None:
        fulfilled = active_reservation().confirm(NOW).fulfill(EXPIRES + timedelta(days=9))

        assert fulfilled.status is ReservationStatus.FULFILLED

    def test_confirmed_reservation_can_be_released(self) -> None:
        assert active_reservation().confirm(NOW).release().status is ReservationStatus.RELEASED

    @pytest.mark.parametrize(
        ("reservation", "holds_stock"),
        [
            (active_reservation(), True),
            (active_reservation().confirm(NOW), True),
            (active_reservation().release(), False),
            (active_reservation().expire(EXPIRES), False),
            (active_reservation().fulfill(NOW), False),
        ],
        ids=["active", "confirmed", "released", "expired", "fulfilled"],
    )
    def test_holds_stock_is_true_only_while_reservation_is_active_or_confirmed(
        self, reservation: Reservation, holds_stock: bool
    ) -> None:
        assert reservation.holds_stock is holds_stock

    @pytest.mark.parametrize(
        "ended",
        [
            active_reservation().release(),
            active_reservation().expire(EXPIRES),
            active_reservation().fulfill(NOW),
        ],
        ids=["released", "expired", "fulfilled"],
    )
    def test_every_transition_is_rejected_when_reservation_has_already_ended(self, ended: Reservation) -> None:
        with pytest.raises(InvalidReservationStateError) as release_error:
            ended.release()
        with pytest.raises(InvalidReservationStateError):
            ended.expire(EXPIRES + timedelta(hours=1))
        with pytest.raises(InvalidReservationStateError):
            ended.fulfill(NOW)
        with pytest.raises(InvalidReservationStateError):
            ended.confirm(NOW)

        assert release_error.value.status == ended.status.value
        assert release_error.value.action == "release"
