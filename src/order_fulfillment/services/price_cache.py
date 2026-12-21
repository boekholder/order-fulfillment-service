from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass

from order_fulfillment.domain.catalog import BundleComponent
from order_fulfillment.domain.pricing import ListPrice


@dataclass(frozen=True, slots=True)
class CacheStats:
    hits: int
    misses: int


class PriceCache:
    """In-process cache of what price resolution reads per item: its list prices and, for a bundle, its components.

    Entries do not depend on time, the list in force is selected on every resolution. An entry stays until it is
    dropped because the data behind it changed: list prices when a price of the item is set, components when the
    bundle's components change.
    """

    def __init__(self) -> None:
        self._prices: dict[str, tuple[ListPrice, ...]] = {}
        self._components: dict[str, tuple[BundleComponent, ...] | None] = {}
        self._hits = 0
        self._misses = 0

    @property
    def stats(self) -> CacheStats:
        return CacheStats(self._hits, self._misses)

    def list_prices(self, sku: str, load: Callable[[str], Sequence[ListPrice]]) -> tuple[ListPrice, ...]:
        if sku in self._prices:
            self._hits += 1
            return self._prices[sku]
        self._misses += 1
        prices = tuple(load(sku))
        self._prices[sku] = prices
        return prices

    def components(
        self, sku: str, load: Callable[[str], Sequence[BundleComponent] | None]
    ) -> tuple[BundleComponent, ...] | None:
        """Components of a bundle, ``None`` for a variant; both outcomes are cached."""
        if sku in self._components:
            self._hits += 1
            return self._components[sku]
        self._misses += 1
        loaded = load(sku)
        components = None if loaded is None else tuple(loaded)
        self._components[sku] = components
        return components

    def forget_prices(self, sku: str) -> None:
        self._prices.pop(sku, None)

    def forget_components(self, sku: str) -> None:
        self._components.pop(sku, None)
