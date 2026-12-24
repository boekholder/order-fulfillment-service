from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Protocol

from order_fulfillment.domain.common.ids import IdGenerator
from order_fulfillment.domain.common.money import Money


@dataclass(frozen=True, slots=True)
class ChargeApproved:
    reference: str


@dataclass(frozen=True, slots=True)
class ChargeDeclined:
    reason: str


type ChargeResult = ChargeApproved | ChargeDeclined


class PaymentGateway(Protocol):
    """The payment provider. Both operations are idempotent per key: repeating a call with a key that was already
    used repeats the first answer and moves no money again."""

    def charge(self, idempotency_key: str, amount: Money, payment_token: str) -> ChargeResult: ...

    def refund(self, idempotency_key: str, charge_reference: str, amount: Money) -> None: ...


@dataclass(frozen=True, slots=True)
class GatewayRefund:
    charge_reference: str
    amount: Money


DECLINING_TOKENS: Mapping[str, str] = {
    "tok_card_declined": "card_declined",
    "tok_insufficient_funds": "insufficient_funds",
}


class SimulatedPaymentGateway:
    """An in-memory payment provider: approves every token except those mapped to a decline reason."""

    def __init__(self, references: IdGenerator, declining_tokens: Mapping[str, str] = DECLINING_TOKENS) -> None:
        self._references = references
        self._declining_tokens = dict(declining_tokens)
        self._charges: dict[str, ChargeResult] = {}
        self._charged: dict[str, Money] = {}
        self._refunds: dict[str, GatewayRefund] = {}

    def charge(self, idempotency_key: str, amount: Money, payment_token: str) -> ChargeResult:
        known = self._charges.get(idempotency_key)
        if known is not None:
            return known
        result: ChargeResult
        reason = self._declining_tokens.get(payment_token)
        if reason is None:
            result = ChargeApproved(self._references.new_id())
            self._charged[result.reference] = amount
        else:
            result = ChargeDeclined(reason)
        self._charges[idempotency_key] = result
        return result

    def refund(self, idempotency_key: str, charge_reference: str, amount: Money) -> None:
        if idempotency_key not in self._refunds:
            self._refunds[idempotency_key] = GatewayRefund(charge_reference, amount)

    @property
    def charged(self) -> Mapping[str, Money]:
        """Money taken, by charge reference."""
        return dict(self._charged)

    @property
    def refunds(self) -> Mapping[str, GatewayRefund]:
        """Money given back, by idempotency key."""
        return dict(self._refunds)
