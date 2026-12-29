from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from hypothesis import given
from hypothesis import strategies as st

from order_fulfillment.domain.common import CurrencyMismatchError, Money
from order_fulfillment.domain.orders import LinePart, Order, OrderLine, OrderStatus
from order_fulfillment.domain.payments import (
    InvalidPaymentRequestError,
    InvalidPaymentStateError,
    Payment,
    PaymentLine,
    PaymentStatus,
    Refund,
    RefundExceedsRefundableError,
    RefundLine,
    RefundReason,
    require_idempotency_key,
    require_payment_token,
)

NOW = datetime(2026, 3, 2, 9, 30, tzinfo=UTC)
LATER = NOW + timedelta(minutes=9)
LATEST = LATER + timedelta(hours=3)


def eur(cents: int) -> Money:
    return Money(cents, "EUR")


def placed_order() -> Order:
    """Line gross amounts 154.38, 26.32 and 105.91 EUR; gross total 286.61 EUR."""
    lines = (
        OrderLine(1, "CHAIR-OAK-L", 3, eur(4990), eur(1497), eur(500), 1900, eur(2465), (LinePart("CHAIR-OAK-L", 3),)),
        OrderLine(2, "LAMP-BRASS", 2, eur(1290), eur(0), eur(120), 700, eur(172), (LinePart("LAMP-BRASS", 2),)),
        OrderLine(3, "TABLE-ASH", 1, eur(8900), eur(0), eur(0), 1900, eur(1691), (LinePart("TABLE-ASH", 1),)),
    )
    return Order("ord-000042", OrderStatus.PLACED, "EUR", None, lines, "res-000017", "DE-EAST", NOW, NOW)


def captured_payment() -> Payment:
    return Payment.captured("pay-000007", placed_order(), "key-capture-1", "ch-000003", NOW)


def refund_lines(*cents: int) -> tuple[RefundLine, ...]:
    return tuple(RefundLine(line_no, eur(amount)) for line_no, amount in enumerate(cents, start=1))


class TestRequireIdempotencyKey:
    @pytest.mark.parametrize("key", ["a", "K", "7", "order-cancelled:ord-000001", "a.b_c-d:e", "x" * 100])
    def test_require_idempotency_key_returns_key_when_it_is_well_formed(self, key: str) -> None:
        assert require_idempotency_key(key) == key

    @pytest.mark.parametrize("key", ["", "x" * 101, "-abc", ":abc", "has space", "tab\tkey", "ümlaut", "a/b"])
    def test_require_idempotency_key_raises_invalid_request_when_key_is_malformed(self, key: str) -> None:
        with pytest.raises(InvalidPaymentRequestError):
            require_idempotency_key(key)


class TestRequirePaymentToken:
    def test_require_payment_token_returns_token_when_it_has_content(self) -> None:
        assert require_payment_token("tok_visa") == "tok_visa"

    @pytest.mark.parametrize("token", ["", "   ", "\t"])
    def test_require_payment_token_raises_invalid_request_when_token_is_blank(self, token: str) -> None:
        with pytest.raises(InvalidPaymentRequestError):
            require_payment_token(token)


class TestCreation:
    def test_captured_takes_gross_total_and_gross_of_every_line_from_the_order(self) -> None:
        payment = captured_payment()

        assert payment == Payment(
            id="pay-000007",
            order_id="ord-000042",
            status=PaymentStatus.CAPTURED,
            amount=eur(28661),
            lines=(PaymentLine(1, eur(15438)), PaymentLine(2, eur(2632)), PaymentLine(3, eur(10591))),
            idempotency_key="key-capture-1",
            created_at=NOW,
            updated_at=NOW,
            gateway_reference="ch-000003",
            decline_reason=None,
            refunds=(),
            version=1,
        )
        assert (payment.currency, payment.refunded_total, payment.refundable) == ("EUR", eur(0), eur(28661))

    def test_declined_keeps_reason_and_leaves_nothing_to_refund(self) -> None:
        payment = Payment.declined("pay-000008", placed_order(), "key-capture-2", "card_declined", NOW)

        assert (payment.status, payment.decline_reason, payment.gateway_reference) == (
            PaymentStatus.DECLINED,
            "card_declined",
            None,
        )
        assert payment.amount == eur(28661)
        assert [line.amount for line in payment.lines] == [eur(15438), eur(2632), eur(10591)]
        assert (payment.refunded_total, payment.refundable) == (eur(0), eur(0))


class TestRefund:
    def test_refund_splits_amount_over_lines_by_their_paid_amounts(self) -> None:
        payment = captured_payment()

        refunded, refund = payment.refund("rfd-000001", eur(10000), RefundReason.GOODWILL, "key-refund-1", LATER)

        assert refund == Refund(
            "rfd-000001", eur(10000), RefundReason.GOODWILL, "key-refund-1", LATER, refund_lines(5387, 918, 3695)
        )
        assert (refunded.status, refunded.version, refunded.updated_at, refunded.created_at) == (
            PaymentStatus.PARTIALLY_REFUNDED,
            2,
            LATER,
            NOW,
        )
        assert refunded.refunds == (refund,)
        assert (refunded.refunded_total, refunded.refundable) == (eur(10000), eur(18661))
        assert [refunded.refunded_for_line(n) for n in (1, 2, 3)] == [eur(5387), eur(918), eur(3695)]

    def test_refund_leaves_the_original_payment_unchanged(self) -> None:
        payment = captured_payment()

        payment.refund("rfd-000001", eur(10000), RefundReason.GOODWILL, "key-refund-1", LATER)

        assert payment == captured_payment()

    def test_second_refund_splits_by_what_is_still_refundable_on_each_line(self) -> None:
        first, _ = captured_payment().refund("rfd-000001", eur(10000), RefundReason.GOODWILL, "key-refund-1", LATER)

        second, refund = first.refund("rfd-000002", eur(7000), RefundReason.RETURNED_GOODS, "key-refund-2", LATEST)

        assert refund.lines == refund_lines(3770, 643, 2587)
        assert [refund.id for refund in second.refunds] == ["rfd-000001", "rfd-000002"]
        assert (second.status, second.version, second.refunded_total, second.refundable) == (
            PaymentStatus.PARTIALLY_REFUNDED,
            3,
            eur(17000),
            eur(11661),
        )
        assert [second.refunded_for_line(n) for n in (1, 2, 3)] == [eur(9157), eur(1561), eur(6282)]

    def test_refund_of_exactly_the_refundable_rest_marks_payment_refunded(self) -> None:
        first, _ = captured_payment().refund("rfd-000001", eur(10000), RefundReason.GOODWILL, "key-refund-1", LATER)

        rest, refund = first.refund("rfd-000002", eur(18661), RefundReason.ORDER_CANCELLED, "key-refund-2", LATEST)

        assert refund.lines == refund_lines(10051, 1714, 6896)
        assert (rest.status, rest.refunded_total, rest.refundable) == (PaymentStatus.REFUNDED, eur(28661), eur(0))
        assert [rest.refunded_for_line(n) for n in (1, 2, 3)] == [eur(15438), eur(2632), eur(10591)]

    def test_refund_of_the_whole_amount_at_once_marks_payment_refunded(self) -> None:
        refunded, refund = captured_payment().refund(
            "rfd-000001", eur(28661), RefundReason.ORDER_CANCELLED, "key-refund-1", LATER
        )

        assert refunded.status is PaymentStatus.REFUNDED
        assert refund.lines == refund_lines(15438, 2632, 10591)

    def test_refund_of_a_single_cent_goes_to_the_line_with_the_largest_share(self) -> None:
        _, refund = captured_payment().refund("rfd-000001", eur(1), RefundReason.GOODWILL, "key-refund-1", LATER)

        assert refund.lines == refund_lines(1, 0, 0)

    def test_refund_gives_nothing_back_on_a_line_that_was_free(self) -> None:
        order = placed_order()
        free_lamp = replace(order.lines[1], unit_price=eur(0), order_discount=eur(0), tax=eur(0))
        lines = (order.lines[0], free_lamp, order.lines[2])
        payment = Payment.captured("pay-1", replace(order, lines=lines), "key-1", "ch-1", NOW)

        _, refund = payment.refund("rfd-1", eur(5000), RefundReason.GOODWILL, "key-2", LATER)

        assert [line.amount for line in payment.lines] == [eur(15438), eur(0), eur(10591)]
        assert refund.lines == refund_lines(2966, 0, 2034)

    def test_refund_raises_exceeds_refundable_when_amount_is_one_cent_more_than_is_left(self) -> None:
        first, _ = captured_payment().refund("rfd-000001", eur(10000), RefundReason.GOODWILL, "key-refund-1", LATER)

        with pytest.raises(RefundExceedsRefundableError) as raised:
            first.refund("rfd-000002", eur(18662), RefundReason.GOODWILL, "key-refund-2", LATEST)

        assert (raised.value.payment_id, raised.value.requested_cents, raised.value.refundable_cents) == (
            "pay-000007",
            18662,
            18661,
        )

    def test_refund_raises_exceeds_refundable_when_payment_is_already_fully_refunded(self) -> None:
        full, _ = captured_payment().refund("rfd-000001", eur(28661), RefundReason.GOODWILL, "key-refund-1", LATER)

        with pytest.raises(RefundExceedsRefundableError) as raised:
            full.refund("rfd-000002", eur(1), RefundReason.GOODWILL, "key-refund-2", LATEST)

        assert raised.value.refundable_cents == 0

    @pytest.mark.parametrize("cents", [0, -1, -500])
    def test_refund_raises_invalid_request_when_amount_is_not_positive(self, cents: int) -> None:
        with pytest.raises(InvalidPaymentRequestError):
            captured_payment().refund("rfd-000001", eur(cents), RefundReason.GOODWILL, "key-refund-1", LATER)

    def test_refund_raises_currency_mismatch_when_amount_is_in_another_currency(self) -> None:
        with pytest.raises(CurrencyMismatchError):
            captured_payment().refund("rfd-000001", Money(500, "USD"), RefundReason.GOODWILL, "key-refund-1", LATER)

    def test_refund_raises_invalid_state_when_payment_was_declined(self) -> None:
        declined = Payment.declined("pay-000008", placed_order(), "key-capture-2", "card_declined", NOW)

        with pytest.raises(InvalidPaymentStateError) as raised:
            declined.refund("rfd-000001", eur(500), RefundReason.GOODWILL, "key-refund-1", LATER)

        assert (raised.value.payment_id, raised.value.status, raised.value.action) == (
            "pay-000008",
            "DECLINED",
            "refund",
        )


line_amounts = st.lists(st.integers(min_value=0, max_value=50_000), min_size=1, max_size=6).filter(
    lambda amounts: sum(amounts) > 0
)


def payment_with_lines(amounts: list[int]) -> Payment:
    lines = tuple(PaymentLine(n, eur(cents)) for n, cents in enumerate(amounts, start=1))
    return Payment("pay-1", "ord-1", PaymentStatus.CAPTURED, eur(sum(amounts)), lines, "key", NOW, NOW, "ch-1")


@given(line_amounts, st.lists(st.integers(min_value=1, max_value=10_000), max_size=8))
def test_refunds_never_give_back_more_on_a_line_than_was_paid_for_it(amounts: list[int], steps: list[int]) -> None:
    payment = payment_with_lines(amounts)
    for number, step in enumerate(steps):
        amount = eur(min(step, payment.refundable.cents))
        if amount.is_zero():
            break
        payment, refund = payment.refund(f"rfd-{number}", amount, RefundReason.GOODWILL, f"key-{number}", LATER)
        assert sum(line.amount.cents for line in refund.lines) == amount.cents
        assert all(not line.amount.is_negative() for line in refund.lines)

    for line in payment.lines:
        assert payment.refunded_for_line(line.line_no) <= line.amount
    assert payment.refunded_total + payment.refundable == payment.amount


@given(line_amounts, st.lists(st.integers(min_value=1, max_value=10_000), max_size=5))
def test_refunding_the_rest_returns_exactly_what_was_paid_on_every_line(amounts: list[int], steps: list[int]) -> None:
    payment = payment_with_lines(amounts)
    for number, step in enumerate(steps):
        amount = eur(min(step, payment.refundable.cents - 1))
        if amount.cents <= 0:
            break
        payment, _ = payment.refund(f"rfd-{number}", amount, RefundReason.GOODWILL, f"key-{number}", LATER)

    payment, _ = payment.refund("rfd-last", payment.refundable, RefundReason.ORDER_CANCELLED, "key-last", LATEST)

    assert payment.status is PaymentStatus.REFUNDED
    assert [payment.refunded_for_line(ln.line_no) for ln in payment.lines] == [ln.amount for ln in payment.lines]


class TestRefundLines:
    def test_refund_lines_gives_back_exactly_the_given_amount_per_line(self) -> None:
        payment, refund = captured_payment().refund_lines(
            "rfd-000002", {2: eur(1316), 3: eur(10591)}, RefundReason.ORDER_CANCELLED, "key-c", LATER
        )

        assert refund == Refund(
            "rfd-000002", eur(11907), RefundReason.ORDER_CANCELLED, "key-c", LATER, refund_lines(0, 1316, 10591)
        )
        assert (payment.status, payment.refunded_total, payment.refundable) == (
            PaymentStatus.PARTIALLY_REFUNDED,
            eur(11907),
            eur(16754),
        )
        assert [payment.refundable_for_line(n) for n in (1, 2, 3)] == [eur(15438), eur(1316), eur(0)]

    def test_refund_lines_marks_payment_refunded_when_it_gives_back_everything_left(self) -> None:
        payment, _ = captured_payment().refund_lines(
            "rfd-000002", {1: eur(15438), 2: eur(2632), 3: eur(10591)}, RefundReason.ORDER_CANCELLED, "key-c", LATER
        )

        assert (payment.status, payment.refundable) == (PaymentStatus.REFUNDED, eur(0))

    def test_refund_lines_accepts_exactly_what_is_left_on_a_line_after_an_earlier_refund(self) -> None:
        refunded, _ = captured_payment().refund("rfd-000001", eur(5000), RefundReason.GOODWILL, "key-g", NOW)
        left = refunded.refundable_for_line(1)

        payment, refund = refunded.refund_lines("rfd-000002", {1: left}, RefundReason.ORDER_CANCELLED, "key-c", LATER)

        assert left == eur(15438) - refunded.refunds[0].amount_for_line(1)
        assert (refund.amount, payment.refundable_for_line(1)) == (left, eur(0))

    def test_refund_lines_raises_exceeds_refundable_when_a_line_gets_one_cent_more_than_is_left(self) -> None:
        payment = captured_payment()

        with pytest.raises(RefundExceedsRefundableError) as raised:
            payment.refund_lines("rfd-000002", {2: eur(2633)}, RefundReason.ORDER_CANCELLED, "key-c", LATER)

        assert (raised.value.requested_cents, raised.value.refundable_cents) == (2633, 2632)

    def test_refund_lines_raises_invalid_request_when_line_was_not_paid_by_this_payment(self) -> None:
        with pytest.raises(InvalidPaymentRequestError, match="line 4"):
            captured_payment().refund_lines("rfd-1", {4: eur(100)}, RefundReason.ORDER_CANCELLED, "key-c", LATER)

    def test_refund_lines_raises_invalid_request_when_an_amount_is_negative(self) -> None:
        with pytest.raises(InvalidPaymentRequestError, match="must not be negative"):
            captured_payment().refund_lines(
                "rfd-1", {1: eur(500), 2: eur(-1)}, RefundReason.ORDER_CANCELLED, "key-c", LATER
            )

    def test_refund_lines_raises_invalid_request_when_nothing_would_be_refunded(self) -> None:
        with pytest.raises(InvalidPaymentRequestError, match="must be positive"):
            captured_payment().refund_lines("rfd-1", {1: eur(0)}, RefundReason.ORDER_CANCELLED, "key-c", LATER)

    def test_refund_lines_accepts_a_refund_of_a_single_cent(self) -> None:
        payment, refund = captured_payment().refund_lines(
            "rfd-1", {1: eur(1)}, RefundReason.ORDER_CANCELLED, "key-c", LATER
        )

        assert refund.amount == eur(1)
        assert payment.status is PaymentStatus.PARTIALLY_REFUNDED

    def test_refund_lines_raises_invalid_state_when_payment_was_declined(self) -> None:
        declined = Payment.declined("pay-000008", placed_order(), "key-capture-2", "insufficient_funds", NOW)

        with pytest.raises(InvalidPaymentStateError):
            declined.refund_lines("rfd-1", {1: eur(100)}, RefundReason.ORDER_CANCELLED, "key-c", LATER)
        assert declined.refundable_for_line(1) == eur(0)
