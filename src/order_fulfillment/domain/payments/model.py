from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import datetime
from enum import StrEnum

from order_fulfillment.domain.common.money import Money, sum_money
from order_fulfillment.domain.orders.model import Order
from order_fulfillment.domain.payments.errors import (
    InvalidPaymentRequestError,
    InvalidPaymentStateError,
    RefundExceedsRefundableError,
)

_IDEMPOTENCY_KEY = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,99}")


def require_idempotency_key(key: str) -> str:
    """Idempotency keys are chosen by the client: 1 to 100 letters, digits or ``_.:-``, starting alphanumeric."""
    if not _IDEMPOTENCY_KEY.fullmatch(key):
        raise InvalidPaymentRequestError(f"invalid idempotency key: {key!r}")
    return key


def require_payment_token(token: str) -> str:
    """The token stands for the customer's payment method; only the gateway can tell whether it is usable."""
    if not token.strip():
        raise InvalidPaymentRequestError("payment token must not be empty")
    return token


class PaymentStatus(StrEnum):
    CAPTURED = "CAPTURED"
    PARTIALLY_REFUNDED = "PARTIALLY_REFUNDED"
    REFUNDED = "REFUNDED"
    DECLINED = "DECLINED"


class RefundReason(StrEnum):
    GOODWILL = "GOODWILL"
    RETURNED_GOODS = "RETURNED_GOODS"
    ORDER_CANCELLED = "ORDER_CANCELLED"


@dataclass(frozen=True, slots=True)
class PaymentLine:
    """The part of a payment that paid for one order line: the line's gross amount."""

    line_no: int
    amount: Money


@dataclass(frozen=True, slots=True)
class RefundLine:
    line_no: int
    amount: Money


@dataclass(frozen=True, slots=True)
class Refund:
    """Money given back from a payment, split over the order lines it was paid for."""

    id: str
    amount: Money
    reason: RefundReason
    idempotency_key: str
    created_at: datetime
    lines: tuple[RefundLine, ...]

    def amount_for_line(self, line_no: int) -> Money:
        return sum_money([line.amount for line in self.lines if line.line_no == line_no], self.amount.currency)


@dataclass(frozen=True, slots=True)
class Payment:
    """One attempt to pay an order, together with everything refunded from it.

    A declined attempt keeps the gateway's ``decline_reason`` and moves no money. A captured payment carries the
    gateway's ``gateway_reference``; refunds may give back at most what was captured, and for every order line at most
    what was paid for that line. ``version`` counts the stored changes, as for orders.
    """

    id: str
    order_id: str
    status: PaymentStatus
    amount: Money
    lines: tuple[PaymentLine, ...]
    idempotency_key: str
    created_at: datetime
    updated_at: datetime
    gateway_reference: str | None = None
    decline_reason: str | None = None
    refunds: tuple[Refund, ...] = ()
    version: int = 1

    @classmethod
    def captured(
        cls, payment_id: str, order: Order, idempotency_key: str, gateway_reference: str, now: datetime
    ) -> Payment:
        """A payment of the order's gross total, line by line."""
        return cls(
            id=payment_id,
            order_id=order.id,
            status=PaymentStatus.CAPTURED,
            amount=order.gross_total,
            lines=_lines_of(order),
            idempotency_key=idempotency_key,
            created_at=now,
            updated_at=now,
            gateway_reference=gateway_reference,
        )

    @classmethod
    def declined(cls, payment_id: str, order: Order, idempotency_key: str, reason: str, now: datetime) -> Payment:
        return cls(
            id=payment_id,
            order_id=order.id,
            status=PaymentStatus.DECLINED,
            amount=order.gross_total,
            lines=_lines_of(order),
            idempotency_key=idempotency_key,
            created_at=now,
            updated_at=now,
            decline_reason=reason,
        )

    @property
    def currency(self) -> str:
        return self.amount.currency

    @property
    def refunded_total(self) -> Money:
        return sum_money([refund.amount for refund in self.refunds], self.currency)

    @property
    def refundable(self) -> Money:
        """What may still be refunded; nothing for a declined attempt, which never took any money."""
        if self.status is PaymentStatus.DECLINED:
            return Money.zero(self.currency)
        return self.amount - self.refunded_total

    def refunded_for_line(self, line_no: int) -> Money:
        return sum_money([refund.amount_for_line(line_no) for refund in self.refunds], self.currency)

    def refundable_for_line(self, line_no: int) -> Money:
        """What may still be refunded for one order line; nothing for a declined attempt."""
        if self.status is PaymentStatus.DECLINED:
            return Money.zero(self.currency)
        paid = sum_money([line.amount for line in self.lines if line.line_no == line_no], self.currency)
        return paid - self.refunded_for_line(line_no)

    def refund(
        self, refund_id: str, amount: Money, reason: RefundReason, idempotency_key: str, now: datetime
    ) -> tuple[Payment, Refund]:
        """Gives back part or all of what is left of the payment.

        The amount is split over the order lines in proportion to what is still refundable on each line, so a line
        is never refunded more than was paid for it and partial refunds add up to the full amount.
        """
        if self.status is PaymentStatus.DECLINED:
            raise InvalidPaymentStateError(self.id, self.status.value, "refund")
        if amount.cents <= 0:
            raise InvalidPaymentRequestError(f"a refund must be positive, got {amount.cents} cents")
        refundable = self.refundable
        if amount > refundable:
            raise RefundExceedsRefundableError(self.id, amount.cents, refundable.cents)

        remaining = [(line.line_no, self.refundable_for_line(line.line_no).cents) for line in self.lines]
        shares = amount.allocate([cents for _, cents in remaining])
        lines = tuple(RefundLine(line_no, share) for (line_no, _), share in zip(remaining, shares, strict=True))
        return self._with_refund(Refund(refund_id, amount, reason, idempotency_key, now, lines), now)

    def refund_lines(
        self,
        refund_id: str,
        amounts: Mapping[int, Money],
        reason: RefundReason,
        idempotency_key: str,
        now: datetime,
    ) -> tuple[Payment, Refund]:
        """Gives back the given amount per order line; lines that are not mentioned get nothing back.

        Every amount must be in the payment's currency and at most what is still refundable for its line, and the
        refund as a whole must be positive.
        """
        if self.status is PaymentStatus.DECLINED:
            raise InvalidPaymentStateError(self.id, self.status.value, "refund")
        known = {line.line_no for line in self.lines}
        for line_no in sorted(amounts):
            if line_no not in known:
                raise InvalidPaymentRequestError(f"payment {self.id!r} did not pay for line {line_no}")
            amount = amounts[line_no]
            if amount.is_negative():
                raise InvalidPaymentRequestError(f"a refund must not be negative, got {amount.cents} cents")
            refundable = self.refundable_for_line(line_no)
            if amount > refundable:
                raise RefundExceedsRefundableError(self.id, amount.cents, refundable.cents)
        lines = tuple(
            RefundLine(line.line_no, amounts.get(line.line_no, Money.zero(self.currency))) for line in self.lines
        )
        total = sum_money([line.amount for line in lines], self.currency)
        if total.cents <= 0:
            raise InvalidPaymentRequestError(f"a refund must be positive, got {total.cents} cents")
        return self._with_refund(Refund(refund_id, total, reason, idempotency_key, now, lines), now)

    def _with_refund(self, refund: Refund, now: datetime) -> tuple[Payment, Refund]:
        status = PaymentStatus.REFUNDED if refund.amount == self.refundable else PaymentStatus.PARTIALLY_REFUNDED
        changed = replace(
            self, status=status, refunds=(*self.refunds, refund), updated_at=now, version=self.version + 1
        )
        return changed, refund


def _lines_of(order: Order) -> tuple[PaymentLine, ...]:
    return tuple(PaymentLine(line.line_no, line.gross) for line in order.lines)
