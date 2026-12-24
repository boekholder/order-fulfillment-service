from __future__ import annotations

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Header, Request, status
from pydantic import BaseModel, StrictStr

from order_fulfillment.api.money import MoneyModel
from order_fulfillment.domain.payments import InvalidPaymentRequestError, Payment, Refund, RefundReason
from order_fulfillment.services.payments import PaymentService

router = APIRouter(tags=["payments"])


def get_payment_service(request: Request) -> PaymentService:
    service: PaymentService = request.app.state.services.payments
    return service


Service = Annotated[PaymentService, Depends(get_payment_service)]
IdempotencyKey = Annotated[str, Header(alias="Idempotency-Key")]


class PaymentIn(BaseModel):
    payment_token: StrictStr


class RefundIn(BaseModel):
    amount: MoneyModel
    reason: StrictStr


class RefundLineOut(BaseModel):
    line_no: int
    amount: MoneyModel


class RefundOut(BaseModel):
    id: str
    amount: MoneyModel
    reason: str
    created_at: datetime
    lines: list[RefundLineOut]

    @classmethod
    def of(cls, refund: Refund) -> RefundOut:
        return cls(
            id=refund.id,
            amount=MoneyModel.of(refund.amount),
            reason=refund.reason.value,
            created_at=refund.created_at,
            lines=[RefundLineOut(line_no=line.line_no, amount=MoneyModel.of(line.amount)) for line in refund.lines],
        )


class PaymentOut(BaseModel):
    id: str
    order_id: str
    status: str
    amount: MoneyModel
    refunded: MoneyModel
    refundable: MoneyModel
    gateway_reference: str | None
    decline_reason: str | None
    created_at: datetime
    updated_at: datetime
    refunds: list[RefundOut]

    @classmethod
    def of(cls, payment: Payment) -> PaymentOut:
        return cls(
            id=payment.id,
            order_id=payment.order_id,
            status=payment.status.value,
            amount=MoneyModel.of(payment.amount),
            refunded=MoneyModel.of(payment.refunded_total),
            refundable=MoneyModel.of(payment.refundable),
            gateway_reference=payment.gateway_reference,
            decline_reason=payment.decline_reason,
            created_at=payment.created_at,
            updated_at=payment.updated_at,
            refunds=[RefundOut.of(refund) for refund in payment.refunds],
        )


@router.post("/orders/{order_id}/payments", status_code=status.HTTP_201_CREATED)
def capture_payment(order_id: str, body: PaymentIn, idempotency_key: IdempotencyKey, service: Service) -> PaymentOut:
    return PaymentOut.of(service.capture(order_id, body.payment_token, idempotency_key))


@router.get("/orders/{order_id}/payments")
def list_order_payments(order_id: str, service: Service) -> list[PaymentOut]:
    return [PaymentOut.of(payment) for payment in service.payments_for_order(order_id)]


@router.get("/payments/{payment_id}")
def get_payment(payment_id: str, service: Service) -> PaymentOut:
    return PaymentOut.of(service.get_payment(payment_id))


@router.post("/payments/{payment_id}/refunds", status_code=status.HTTP_201_CREATED)
def refund_payment(payment_id: str, body: RefundIn, idempotency_key: IdempotencyKey, service: Service) -> PaymentOut:
    if body.reason not in RefundReason:
        raise InvalidPaymentRequestError(f"unknown refund reason: {body.reason!r}")
    payment = service.refund(payment_id, body.amount.to_money(), RefundReason(body.reason), idempotency_key)
    return PaymentOut.of(payment)
