from __future__ import annotations

import re
from decimal import Decimal

from pydantic import BaseModel, StrictStr

from order_fulfillment.domain.common import InvalidInputError, Money

_AMOUNT = re.compile(r"-?\d+(\.\d{1,2})?")
_CURRENCY = re.compile(r"[A-Z]{3}")


class InvalidAmountError(InvalidInputError):
    code = "invalid_amount"


class MoneyModel(BaseModel):
    """An amount as a decimal string with at most two decimal places, e.g. ``"12.30"``, and its currency."""

    amount: StrictStr
    currency: StrictStr

    @classmethod
    def of(cls, money: Money) -> MoneyModel:
        units, cents = divmod(abs(money.cents), 100)
        sign = "-" if money.cents < 0 else ""
        return cls(amount=f"{sign}{units}.{cents:02d}", currency=money.currency)

    def to_money(self) -> Money:
        if not _AMOUNT.fullmatch(self.amount):
            raise InvalidAmountError(f"invalid amount: {self.amount!r}")
        if not _CURRENCY.fullmatch(self.currency):
            raise InvalidAmountError(f"invalid currency code: {self.currency!r}")
        return Money(int(Decimal(self.amount) * 100), self.currency)
