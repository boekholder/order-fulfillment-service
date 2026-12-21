import sqlite3
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from order_fulfillment.domain.common import FixedClock, Money
from order_fulfillment.domain.pricing import DiscountKind, DiscountRule, DiscountScope, Period
from order_fulfillment.services.catalog import CatalogService
from order_fulfillment.services.pricing import PricingService
from tests.conftest import START
from tests.services.catalog_support import catalog_service

LONG_AGO = START - timedelta(days=60)


@dataclass(frozen=True)
class Shop:
    catalog: CatalogService
    pricing: PricingService


def eur(cents: int) -> Money:
    return Money(cents, "EUR")


def usd(cents: int) -> Money:
    return Money(cents, "USD")


def priced_shop(connection: sqlite3.Connection, clock: FixedClock) -> Shop:
    """The catalog of ``catalog_service`` with a standard EUR list and tax rates.

    CHAIR-OAK-L 49.90, CHAIR-ASH-M 37.25, LAMP-BRASS 12.90; bundles have no own price.
    HOME is taxed at 19 %, LIGHT at 7 %.
    """
    catalog = catalog_service(connection, clock)
    pricing = PricingService(connection, clock, catalog)
    pricing.create_price_list("BASE", "Standard", "EUR", 5, LONG_AGO)
    pricing.set_price("BASE", "CHAIR-OAK-L", eur(4990))
    pricing.set_price("BASE", "CHAIR-ASH-M", eur(3725))
    pricing.set_price("BASE", "LAMP-BRASS", eur(1290))
    pricing.set_tax_rate("HOME", 1900)
    pricing.set_tax_rate("LIGHT", 700)
    return Shop(catalog, pricing)


def discount(code: str, scope: DiscountScope, **fields: Any) -> DiscountRule:
    values: dict[str, Any] = {"kind": DiscountKind.PERCENTAGE, "period": Period(LONG_AGO)}
    values.update(fields)
    return DiscountRule(code=code, name=code.title(), scope=scope, **values)
