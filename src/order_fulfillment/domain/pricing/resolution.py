"""Finding the unit price of an item in a currency at an instant."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Protocol

from order_fulfillment.domain.catalog.model import BundleComponent
from order_fulfillment.domain.common.money import Money
from order_fulfillment.domain.pricing.errors import MissingExchangeRateError, MissingPriceError
from order_fulfillment.domain.pricing.model import ExchangeRate, ListPrice


class PriceSource(Protocol):
    def list_prices(self, sku: str) -> Sequence[ListPrice]:
        """Prices of the item in all price lists, regardless of currency and period."""
        ...

    def components(self, sku: str) -> Sequence[BundleComponent] | None:
        """Direct components of a bundle; ``None`` for a variant."""
        ...

    def exchange_rate(self, source: str, target: str) -> ExchangeRate | None: ...


def select_list_price(candidates: Sequence[ListPrice], currency: str, at: datetime) -> ListPrice | None:
    """The price from the list in force with the lowest priority value, then the lowest code."""
    matching = [c for c in candidates if c.unit_price.currency == currency and c.period.contains(at)]
    return min(matching, key=lambda c: (c.priority, c.price_list_code), default=None)


class PriceResolver:
    """Resolves unit prices, trying in this order:

    1. a list price in the requested currency,
    2. a list price in the base currency, converted into the requested currency,
    3. for a bundle, the sum of its components' unit prices times their quantities, each resolved the same way.

    ``MissingPriceError`` names the first item, in component order, that has no price by any of these rules.
    """

    def __init__(self, source: PriceSource, base_currency: str) -> None:
        self._source = source
        self._base_currency = base_currency

    def unit_price(self, sku: str, currency: str, at: datetime) -> Money:
        candidates = self._source.list_prices(sku)
        own = select_list_price(candidates, currency, at)
        if own is not None:
            return own.unit_price
        if currency != self._base_currency:
            base = select_list_price(candidates, self._base_currency, at)
            if base is not None:
                return self._convert(base.unit_price, currency)
        components = self._source.components(sku)
        if components is None:
            raise MissingPriceError(sku, currency)
        total = Money.zero(currency)
        for component in components:
            total = total + self.unit_price(component.sku, currency, at).times(component.quantity)
        return total

    def _convert(self, amount: Money, currency: str) -> Money:
        rate = self._source.exchange_rate(amount.currency, currency)
        if rate is None:
            raise MissingExchangeRateError(amount.currency, currency)
        return rate.convert(amount)
