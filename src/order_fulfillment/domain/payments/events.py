from __future__ import annotations

from order_fulfillment.domain.common.events import DomainEvent, JsonValue
from order_fulfillment.domain.payments.model import Payment, Refund

PAYMENT_CAPTURED = "payments.payment_captured"
PAYMENT_DECLINED = "payments.payment_declined"
REFUND_ISSUED = "payments.refund_issued"


def payment_captured(payment: Payment) -> DomainEvent:
    payload = _payment_payload(payment)
    payload["gateway_reference"] = payment.gateway_reference
    return DomainEvent(PAYMENT_CAPTURED, payment.id, payment.created_at, payload)


def payment_declined(payment: Payment) -> DomainEvent:
    payload = _payment_payload(payment)
    payload["reason"] = payment.decline_reason
    return DomainEvent(PAYMENT_DECLINED, payment.id, payment.created_at, payload)


def refund_issued(payment: Payment, refund: Refund) -> DomainEvent:
    """``payment`` is the payment after the refund, so its totals include it."""
    lines: list[JsonValue] = [{"line_no": line.line_no, "amount_cents": line.amount.cents} for line in refund.lines]
    return DomainEvent(
        event_type=REFUND_ISSUED,
        aggregate_id=payment.id,
        occurred_at=refund.created_at,
        payload={
            "refund_id": refund.id,
            "payment_id": payment.id,
            "order_id": payment.order_id,
            "currency": payment.currency,
            "amount_cents": refund.amount.cents,
            "refunded_total_cents": payment.refunded_total.cents,
            "reason": refund.reason.value,
            "lines": lines,
        },
    )


def _payment_payload(payment: Payment) -> dict[str, JsonValue]:
    return {
        "payment_id": payment.id,
        "order_id": payment.order_id,
        "currency": payment.currency,
        "amount_cents": payment.amount.cents,
    }
