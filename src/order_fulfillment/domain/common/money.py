from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from enum import Enum, auto
from fractions import Fraction

from order_fulfillment.domain.common.errors import CurrencyMismatchError

_CURRENCY_CODE = re.compile(r"[A-Z]{3}")


class Rounding(Enum):
    """Rounding of fractional cents.

    HALF_UP rounds ties away from zero (commercial rounding, used for tax).
    HALF_EVEN rounds ties to the nearest even cent (banker's rounding, used for currency conversion).
    """

    HALF_UP = auto()
    HALF_EVEN = auto()


@dataclass(frozen=True, slots=True)
class Money:
    """An amount in the minor unit (cents) of an ISO 4217 currency."""

    cents: int
    currency: str

    def __post_init__(self) -> None:
        if type(self.cents) is not int:
            raise TypeError(f"cents must be an int, got {type(self.cents).__name__}")
        if not _CURRENCY_CODE.fullmatch(self.currency):
            raise ValueError(f"invalid currency code: {self.currency!r}")

    @classmethod
    def zero(cls, currency: str) -> Money:
        return cls(0, currency)

    def is_zero(self) -> bool:
        return self.cents == 0

    def is_negative(self) -> bool:
        return self.cents < 0

    def __add__(self, other: Money) -> Money:
        self._require_same_currency(other)
        return Money(self.cents + other.cents, self.currency)

    def __sub__(self, other: Money) -> Money:
        self._require_same_currency(other)
        return Money(self.cents - other.cents, self.currency)

    def __neg__(self) -> Money:
        return Money(-self.cents, self.currency)

    def __lt__(self, other: Money) -> bool:
        self._require_same_currency(other)
        return self.cents < other.cents

    def __le__(self, other: Money) -> bool:
        self._require_same_currency(other)
        return self.cents <= other.cents

    def __gt__(self, other: Money) -> bool:
        self._require_same_currency(other)
        return self.cents > other.cents

    def __ge__(self, other: Money) -> bool:
        self._require_same_currency(other)
        return self.cents >= other.cents

    def times(self, quantity: int) -> Money:
        """Multiplies by a whole quantity; the result is exact."""
        if type(quantity) is not int:
            raise TypeError(f"quantity must be an int, got {type(quantity).__name__}")
        return Money(self.cents * quantity, self.currency)

    def multiply(self, factor: Decimal | Fraction | int, rounding: Rounding) -> Money:
        """Multiplies by a rational factor and rounds the result to whole cents."""
        if isinstance(factor, float) or not isinstance(factor, Decimal | Fraction | int):
            raise TypeError(f"factor must be Decimal, Fraction or int, got {type(factor).__name__}")
        exact = Fraction(self.cents) * Fraction(factor)
        return Money(_round_fraction(exact, rounding), self.currency)

    def allocate(self, ratios: Sequence[int]) -> list[Money]:
        """Splits the amount by integer ratios without losing or creating cents.

        Uses the largest remainder method: every part first gets the floor of its exact share, the remaining cents go
        one each to the parts with the largest fractional remainder; ties go to the earlier part. Negative amounts are
        split like their absolute value and then negated.
        """
        if not ratios:
            raise ValueError("ratios must not be empty")
        if any(type(r) is not int or r < 0 for r in ratios):
            raise ValueError("ratios must be non-negative integers")
        total = sum(ratios)
        if total == 0:
            raise ValueError("ratios must not all be zero")

        amount = abs(self.cents)
        shares = [amount * r // total for r in ratios]
        remainders = [amount * r % total for r in ratios]
        leftover = amount - sum(shares)
        by_remainder = sorted(range(len(ratios)), key=lambda i: (-remainders[i], i))
        for index in by_remainder[:leftover]:
            shares[index] += 1

        sign = -1 if self.cents < 0 else 1
        return [Money(sign * share, self.currency) for share in shares]

    def _require_same_currency(self, other: Money) -> None:
        if self.currency != other.currency:
            raise CurrencyMismatchError(self.currency, other.currency)


def sum_money(amounts: Sequence[Money], currency: str) -> Money:
    """Adds amounts of one currency; an empty sequence yields zero in the given currency."""
    total = Money.zero(currency)
    for amount in amounts:
        total = total + amount
    return total


def _round_fraction(value: Fraction, rounding: Rounding) -> int:
    floor = value.numerator // value.denominator
    remainder = value - floor
    half = Fraction(1, 2)
    if remainder > half:
        return floor + 1
    if remainder < half:
        return floor
    if rounding is Rounding.HALF_EVEN:
        return floor if floor % 2 == 0 else floor + 1
    return floor + 1 if value > 0 else floor
