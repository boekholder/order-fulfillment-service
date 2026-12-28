from __future__ import annotations

import sqlite3

from order_fulfillment.domain.common import Clock, IdGenerator, Money
from order_fulfillment.domain.orders import CancellationReason
from order_fulfillment.domain.payments import (
    ChargeDeclined,
    IdempotencyKeyReusedError,
    Payment,
    PaymentDeclinedError,
    PaymentGateway,
    PaymentNotFoundError,
    PaymentStatus,
    Refund,
    RefundReason,
    require_idempotency_key,
    require_payment_token,
)
from order_fulfillment.domain.payments import events as payment_events
from order_fulfillment.persistence.database import transaction
from order_fulfillment.persistence.outbox import OutboxRepository
from order_fulfillment.persistence.payments import PaymentRepository
from order_fulfillment.services.orders import OrderService


class PaymentService:
    """Use cases around payments. Each writing method is one transaction, including the order it pays or cancels.

    The gateway is called inside the transaction with the client's idempotency key. If the transaction is rolled back
    after the gateway moved money, the client retries with the same key and the gateway repeats its first answer
    instead of moving the money again.
    """

    def __init__(
        self,
        connection: sqlite3.Connection,
        clock: Clock,
        payment_ids: IdGenerator,
        refund_ids: IdGenerator,
        gateway: PaymentGateway,
        orders: OrderService,
    ) -> None:
        self._connection = connection
        self._clock = clock
        self._payment_ids = payment_ids
        self._refund_ids = refund_ids
        self._gateway = gateway
        self._orders = orders
        self._payments = PaymentRepository(connection)
        self._outbox = OutboxRepository(connection)

    def capture(self, order_id: str, payment_token: str, idempotency_key: str) -> Payment:
        """Charges the order's gross total and marks the order as paid.

        A declined charge is recorded and cancels the order, which gives its stock back; the caller then gets a
        ``PaymentDeclinedError``. Repeating a request with the same key returns the recorded outcome again.
        """
        require_payment_token(payment_token)
        require_idempotency_key(idempotency_key)
        with transaction(self._connection):
            payment = self._payments.by_idempotency_key(idempotency_key)
            if payment is None:
                payment = self._capture_new(order_id, payment_token, idempotency_key)
            elif payment.order_id != order_id:
                raise IdempotencyKeyReusedError(idempotency_key)
        if payment.status is PaymentStatus.DECLINED:
            assert payment.decline_reason is not None
            raise PaymentDeclinedError(payment.id, payment.order_id, payment.decline_reason)
        return payment

    def get_payment(self, payment_id: str) -> Payment:
        payment = self._payments.get(payment_id)
        if payment is None:
            raise PaymentNotFoundError(payment_id)
        return payment

    def payments_for_order(self, order_id: str) -> list[Payment]:
        """Every attempt to pay the order, oldest first; unknown orders raise ``OrderNotFoundError``."""
        self._orders.get_order(order_id)
        return self._payments.for_order(order_id)

    def refund(self, payment_id: str, amount: Money, reason: RefundReason, idempotency_key: str) -> Payment:
        """Gives back part of a payment. Repeating a request with the same key returns the payment unchanged."""
        require_idempotency_key(idempotency_key)
        with transaction(self._connection):
            known = self._payments.refund_by_idempotency_key(idempotency_key)
            if known is not None:
                known_payment_id, known_refund = known
                if (known_payment_id, known_refund.amount, known_refund.reason) != (payment_id, amount, reason):
                    raise IdempotencyKeyReusedError(idempotency_key)
                return self.get_payment(payment_id)
            return self._refund(self.get_payment(payment_id), amount, reason, idempotency_key)

    def refund_cancelled_order(self, order_id: str) -> Payment | None:
        """Gives back what the customer paid for the goods of a cancelled order that were not shipped.

        Every order line gets back the value of its unshipped units, but never more than is still refundable for it,
        so earlier refunds are taken into account; for an order that never shipped anything this is whatever is left
        of the payment. Does nothing if the order was never paid or nothing is left to refund. The refund is keyed by
        the order, so handling the same cancellation twice, or in two concurrent handlers, refunds only once.
        """
        key = f"order-cancelled:{order_id}"
        with transaction(self._connection):
            payment = self._payments.captured_for_order(order_id)
            if payment is None or self._payments.refund_by_idempotency_key(key) is not None:
                return payment
            order = self._orders.get_order(order_id)
            amounts = {
                line.line_no: min(line.unshipped_value, payment.refundable_for_line(line.line_no))
                for line in order.lines
            }
            if all(amount.is_zero() for amount in amounts.values()):
                return payment
            refunded, refund = payment.refund_lines(
                self._refund_ids.new_id(), amounts, RefundReason.ORDER_CANCELLED, key, self._clock.now()
            )
            return self._store_refund(payment, refunded, refund)

    def _capture_new(self, order_id: str, payment_token: str, idempotency_key: str) -> Payment:
        order = self._orders.payable_order(order_id)
        now = self._clock.now()
        result = self._gateway.charge(idempotency_key, order.gross_total, payment_token)
        payment_id = self._payment_ids.new_id()
        if isinstance(result, ChargeDeclined):
            payment = Payment.declined(payment_id, order, idempotency_key, result.reason, now)
            self._payments.add(payment)
            self._orders.cancel_within_transaction(order_id, CancellationReason.PAYMENT_DECLINED)
            self._outbox.append(payment_events.payment_declined(payment))
        else:
            payment = Payment.captured(payment_id, order, idempotency_key, result.reference, now)
            self._payments.add(payment)
            self._orders.mark_paid_within_transaction(order_id)
            self._outbox.append(payment_events.payment_captured(payment))
        return payment

    def _refund(self, payment: Payment, amount: Money, reason: RefundReason, idempotency_key: str) -> Payment:
        refunded, refund = payment.refund(self._refund_ids.new_id(), amount, reason, idempotency_key, self._clock.now())
        return self._store_refund(payment, refunded, refund)

    def _store_refund(self, payment: Payment, refunded: Payment, refund: Refund) -> Payment:
        assert payment.gateway_reference is not None
        self._gateway.refund(refund.idempotency_key, payment.gateway_reference, refund.amount)
        self._payments.update(refunded, expected_version=payment.version)
        self._payments.add_refund(payment.id, refund)
        self._outbox.append(payment_events.refund_issued(refunded, refund))
        return refunded
