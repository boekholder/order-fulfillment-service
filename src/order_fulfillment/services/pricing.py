from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal

from order_fulfillment.domain.catalog import Bundle, BundleComponent
from order_fulfillment.domain.catalog import events as catalog_events
from order_fulfillment.domain.common import Clock, DomainEvent, Money
from order_fulfillment.domain.pricing import (
    CouponNotValidError,
    DiscountRule,
    DiscountScope,
    DuplicateCouponError,
    DuplicateDiscountError,
    DuplicatePriceListError,
    ExchangeRate,
    InvalidQuoteRequestError,
    ListPrice,
    Period,
    PriceList,
    PriceResolver,
    Quote,
    QuoteLineInput,
    TaxRate,
    UnknownCouponError,
    UnknownDiscountError,
    UnknownPriceListError,
    build_quote,
    is_valid_currency,
    tax_rate_for,
)
from order_fulfillment.domain.pricing import events as pricing_events
from order_fulfillment.persistence.database import transaction
from order_fulfillment.persistence.outbox import OutboxRepository
from order_fulfillment.persistence.pricing import (
    DiscountRuleRepository,
    ExchangeRateRepository,
    PriceListRepository,
    PriceRepository,
    TaxRateRepository,
)
from order_fulfillment.services.catalog import CatalogService
from order_fulfillment.services.price_cache import CacheStats, PriceCache


class PricingService:
    """Use cases around price lists, tax rates, exchange rates, discounts and quotes.

    Every writing method is one transaction. Prices of items without a list price in the requested currency are
    derived from ``base_currency``.
    """

    def __init__(
        self,
        connection: sqlite3.Connection,
        clock: Clock,
        catalog: CatalogService,
        base_currency: str = "EUR",
        cache: PriceCache | None = None,
    ) -> None:
        if not is_valid_currency(base_currency):
            raise ValueError(f"invalid base currency: {base_currency!r}")
        self._connection = connection
        self._clock = clock
        self._catalog = catalog
        self._base_currency = base_currency
        self._cache = PriceCache() if cache is None else cache
        self._price_lists = PriceListRepository(connection)
        self._prices = PriceRepository(connection)
        self._tax_rates = TaxRateRepository(connection)
        self._exchange_rates = ExchangeRateRepository(connection)
        self._discounts = DiscountRuleRepository(connection)
        self._outbox = OutboxRepository(connection)
        self._resolver = PriceResolver(
            _CachedPriceSource(self._cache, self._prices, self._exchange_rates, catalog), base_currency
        )

    @property
    def base_currency(self) -> str:
        return self._base_currency

    @property
    def cache_stats(self) -> CacheStats:
        return self._cache.stats

    def create_price_list(
        self,
        code: str,
        name: str,
        currency: str,
        priority: int,
        valid_from: datetime,
        valid_until: datetime | None = None,
    ) -> PriceList:
        price_list = PriceList(code, name, currency, priority, Period(valid_from, valid_until))
        with transaction(self._connection):
            if self._price_lists.get(code) is not None:
                raise DuplicatePriceListError(code)
            self._price_lists.add(price_list)
        return price_list

    def list_price_lists(self) -> list[PriceList]:
        return self._price_lists.list_all()

    def set_price(self, price_list_code: str, sku: str, unit_price: Money) -> ListPrice:
        """Sets or replaces the item's price in the list; the amount must be in the list's currency."""
        with transaction(self._connection):
            price_list = self._price_lists.get(price_list_code)
            if price_list is None:
                raise UnknownPriceListError(price_list_code)
            listed = price_list.price(unit_price)
            self._catalog.get_item(sku)
            previous_cents = self._prices.get_cents(price_list_code, sku)
            previous = None if previous_cents is None else Money(previous_cents, price_list.currency)
            self._prices.set(price_list_code, sku, unit_price.cents)
            self._outbox.append(
                pricing_events.price_changed(price_list_code, sku, unit_price, previous, self._clock.now())
            )
        self._cache.forget_prices(sku)
        return listed

    def price_of(self, sku: str, currency: str) -> Money:
        """The unit price of an item in a currency now."""
        self._require_currency(currency)
        self._catalog.get_item(sku)
        return self._resolver.unit_price(sku, currency, self._clock.now())

    def set_tax_rate(self, category_code: str, rate_bp: int) -> TaxRate:
        tax_rate = TaxRate(category_code, rate_bp)
        with transaction(self._connection):
            self._catalog.category_path(category_code)
            self._tax_rates.set(tax_rate)
        return tax_rate

    def tax_rate_of(self, category_code: str) -> int:
        """The rate that applies to items in the category, possibly inherited from a parent category."""
        path = [category.code for category in self._catalog.category_path(category_code)]
        return tax_rate_for(path, self._tax_rates.all())

    def set_exchange_rate(self, source: str, target: str, rate: Decimal) -> ExchangeRate:
        exchange_rate = ExchangeRate(source, target, rate)
        with transaction(self._connection):
            self._exchange_rates.set(exchange_rate)
        return exchange_rate

    def define_discount(self, rule: DiscountRule) -> DiscountRule:
        with transaction(self._connection):
            if self._discounts.get(rule.code) is not None:
                raise DuplicateDiscountError(rule.code)
            if rule.coupon_code is not None and self._discounts.by_coupon(rule.coupon_code) is not None:
                raise DuplicateCouponError(rule.coupon_code)
            if rule.scope is DiscountScope.ITEM:
                assert rule.target is not None
                self._catalog.get_item(rule.target)
            elif rule.scope is DiscountScope.CATEGORY:
                assert rule.target is not None
                self._catalog.category_path(rule.target)
            self._discounts.add(rule)
        return rule

    def get_discount(self, code: str) -> DiscountRule:
        rule = self._discounts.get(code)
        if rule is None:
            raise UnknownDiscountError(code)
        return rule

    def quote(self, items: Sequence[tuple[str, int]], currency: str, coupon_code: str | None = None) -> Quote:
        """Prices items, given as SKU and quantity, in a currency now.

        Every item must exist and be sellable, the same rules as for ordering apply. A given coupon must exist and be
        valid now; whether its discount applies depends on its conditions like for any other discount.
        """
        self._require_currency(currency)
        self._catalog.explode(items)
        now = self._clock.now()
        if coupon_code is not None:
            coupon_rule = self._discounts.by_coupon(coupon_code)
            if coupon_rule is None:
                raise UnknownCouponError(coupon_code)
            if not coupon_rule.period.contains(now):
                raise CouponNotValidError(coupon_code)
        rates = self._tax_rates.all()
        inputs: list[QuoteLineInput] = []
        for sku, quantity in items:
            path = tuple(category.code for category in self._catalog.category_path(self._catalog.category_of(sku)))
            inputs.append(
                QuoteLineInput(
                    sku=sku,
                    quantity=quantity,
                    unit_price=self._resolver.unit_price(sku, currency, now),
                    category_path=path,
                    tax_rate_bp=tax_rate_for(path, rates),
                )
            )
        return build_quote(inputs, self._discounts.list_all(), now, currency, coupon_code)

    def handle_event(self, event: DomainEvent) -> None:
        """Drops cached data that an event from this or another service instance makes stale."""
        if event.event_type == catalog_events.BUNDLE_CHANGED:
            self._cache.forget_components(event.aggregate_id)
        elif event.event_type == pricing_events.PRICE_CHANGED:
            sku = event.payload["sku"]
            assert isinstance(sku, str)
            self._cache.forget_prices(sku)

    def _require_currency(self, currency: str) -> None:
        if not is_valid_currency(currency):
            raise InvalidQuoteRequestError(f"invalid currency code: {currency!r}")


class _CachedPriceSource:
    """Reads list prices and bundle components through the cache, exchange rates directly."""

    def __init__(
        self,
        cache: PriceCache,
        prices: PriceRepository,
        exchange_rates: ExchangeRateRepository,
        catalog: CatalogService,
    ) -> None:
        self._cache = cache
        self._prices = prices
        self._exchange_rates = exchange_rates
        self._catalog = catalog

    def list_prices(self, sku: str) -> Sequence[ListPrice]:
        return self._cache.list_prices(sku, self._prices.for_sku)

    def components(self, sku: str) -> Sequence[BundleComponent] | None:
        return self._cache.components(sku, self._load_components)

    def exchange_rate(self, source: str, target: str) -> ExchangeRate | None:
        return self._exchange_rates.get(source, target)

    def _load_components(self, sku: str) -> Sequence[BundleComponent] | None:
        item = self._catalog.get_item(sku)
        return item.components if isinstance(item, Bundle) else None
