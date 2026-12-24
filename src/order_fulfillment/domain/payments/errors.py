from order_fulfillment.domain.common.errors import ConflictError, InvalidInputError, NotFoundError


class InvalidPaymentRequestError(InvalidInputError):
    code = "invalid_payment_request"


class PaymentNotFoundError(NotFoundError):
    code = "payment_not_found"

    def __init__(self, payment_id: str) -> None:
        super().__init__(f"payment {payment_id!r} does not exist")
        self.payment_id = payment_id


class PaymentDeclinedError(ConflictError):
    code = "payment_declined"

    def __init__(self, payment_id: str, order_id: str, reason: str) -> None:
        super().__init__(f"payment {payment_id!r} for order {order_id!r} was declined: {reason}")
        self.payment_id = payment_id
        self.order_id = order_id
        self.reason = reason


class InvalidPaymentStateError(ConflictError):
    code = "invalid_payment_state"

    def __init__(self, payment_id: str, status: str, action: str) -> None:
        super().__init__(f"cannot {action} payment {payment_id!r} in status {status}")
        self.payment_id = payment_id
        self.status = status
        self.action = action


class RefundExceedsRefundableError(ConflictError):
    code = "refund_exceeds_refundable"

    def __init__(self, payment_id: str, requested_cents: int, refundable_cents: int) -> None:
        super().__init__(
            f"cannot refund {requested_cents} cents of payment {payment_id!r}, only {refundable_cents} cents are left"
        )
        self.payment_id = payment_id
        self.requested_cents = requested_cents
        self.refundable_cents = refundable_cents


class IdempotencyKeyReusedError(ConflictError):
    code = "idempotency_key_reused"

    def __init__(self, idempotency_key: str) -> None:
        super().__init__(f"idempotency key {idempotency_key!r} was already used for a different request")
        self.idempotency_key = idempotency_key


class ConcurrentPaymentUpdateError(ConflictError):
    code = "concurrent_payment_update"

    def __init__(self, payment_id: str) -> None:
        super().__init__(f"payment {payment_id!r} was changed by someone else; reload and retry")
        self.payment_id = payment_id
