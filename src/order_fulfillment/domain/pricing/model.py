from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from order_fulfillment.domain.common.errors import CurrencyMismatchError
from order_fulfillment.domain.common.money import Money, Rounding
from order_fulfillment.domain.pricing.errors import (
    InvalidExchangeRateError,
    InvalidPeriodError,
    InvalidPriceError,
    InvalidPriceListError,
)

_CODE = re.compile(r"[A-Z0-9][A-Z0-9-]*")
_CURRENCY = re.compile(r"[A-Z]{3}")


def is_valid_code(value: str) -> bool:
    """Codes of price lists, discounts and coupons: uppercase letters, digits and dashes, not starting with a dash."""
    return _CODE.fullmatch(value) is not None


def is_valid_currency(value: str) -> bool:
    return _CURRENCY.fullmatch(value) is not None


@dataclass(frozen=True, slots=True)
class Period:
    """A time span from ``valid_from`` up to, but not including, ``valid_until``; open-ended without ``valid_until``."""

    valid_from: datetime
    valid_until: datetime | None = None

    def __post_init__(self) -> None:
        if self.valid_from.utcoffset() is None:
            raise InvalidPeriodError("valid_from must be timezone-aware")
        if self.valid_until is not None:
            if self.valid_until.utcoffset() is None:
                raise InvalidPeriodError("valid_until must be timezone-aware")
            if self.valid_until <= self.valid_from:
                raise InvalidPeriodError("valid_until must be after valid_from")

    def contains(self, instant: datetime) -> bool:
        if instant < self.valid_from:
            return False
        return self.valid_until is None or instant < self.valid_until


@dataclass(frozen=True, slots=True)
class PriceList:
    """Prices of items in one currency for a period.

    When several lists in the same currency price an item at the same time, the list with the lower priority value
    wins, e.g. a seasonal sale list over the standard list.
    """

    code: str
    name: str
    currency: str
    priority: int
    period: Period

    def __post_init__(self) -> None:
        if not is_valid_code(self.code):
            raise InvalidPriceListError(f"invalid price list code: {self.code!r}")
        if not self.name.strip():
            raise InvalidPriceListError("price list name must not be empty")
        if not is_valid_currency(self.currency):
            raise InvalidPriceListError(f"invalid currency code: {self.currency!r}")
        if type(self.priority) is not int or self.priority < 0:
            raise InvalidPriceListError(f"priority must be a non-negative integer, got {self.priority!r}")

    def price(self, unit_price: Money) -> ListPrice:
        """The list's price for one item; the amount must be in the list's currency."""
        if unit_price.currency != self.currency:
            raise CurrencyMismatchError(unit_price.currency, self.currency)
        return ListPrice(self.code, self.priority, self.period, unit_price)


@dataclass(frozen=True, slots=True)
class ListPrice:
    """The unit price of one item in one price list, together with what decides between competing lists."""

    price_list_code: str
    priority: int
    period: Period
    unit_price: Money

    def __post_init__(self) -> None:
        if self.unit_price.is_negative():
            raise InvalidPriceError(f"unit price must not be negative, got {self.unit_price.cents} cents")


@dataclass(frozen=True, slots=True)
class ExchangeRate:
    """One unit of ``source`` is worth ``rate`` units of ``target``."""

    source: str
    target: str
    rate: Decimal

    def __post_init__(self) -> None:
        for currency in (self.source, self.target):
            if not is_valid_currency(currency):
                raise InvalidExchangeRateError(f"invalid currency code: {currency!r}")
        if self.source == self.target:
            raise InvalidExchangeRateError("source and target currency must differ")
        if not isinstance(self.rate, Decimal) or not self.rate.is_finite() or self.rate <= 0:
            raise InvalidExchangeRateError(f"rate must be a positive decimal, got {self.rate!r}")

    def convert(self, amount: Money) -> Money:
        """Converts to the target currency; fractional cents are rounded half to even."""
        if amount.currency != self.source:
            raise CurrencyMismatchError(amount.currency, self.source)
        return Money(amount.multiply(self.rate, Rounding.HALF_EVEN).cents, self.target)
