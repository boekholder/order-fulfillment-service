import sqlite3
from datetime import timedelta

from order_fulfillment.domain.common import DomainEvent, FixedClock
from order_fulfillment.services.price_cache import CacheStats
from order_fulfillment.services.pricing import PricingService
from tests.conftest import START
from tests.services.catalog_support import parts
from tests.services.inventory_support import outbox_events
from tests.services.pricing_support import eur, priced_shop


def last_event(connection: sqlite3.Connection, event_type: str) -> DomainEvent:
    return [event for event in outbox_events(connection) if event.event_type == event_type][-1]


class TestCacheHits:
    def test_repeated_price_lookup_is_served_from_cache(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        pricing = priced_shop(connection, clock).pricing

        first = pricing.price_of("CHAIR-OAK-L", "EUR")
        after_first = pricing.cache_stats
        second = pricing.price_of("CHAIR-OAK-L", "EUR")

        assert first == second == eur(4990)
        assert after_first == CacheStats(hits=0, misses=1)
        assert pricing.cache_stats == CacheStats(hits=1, misses=1)

    def test_bundle_lookup_caches_bundle_prices_components_and_component_prices(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        pricing = priced_shop(connection, clock).pricing

        pricing.price_of("SET-PAIR", "EUR")
        after_first = pricing.cache_stats
        pricing.price_of("SET-PAIR", "EUR")

        assert after_first == CacheStats(hits=0, misses=4)
        assert pricing.cache_stats == CacheStats(hits=4, misses=4)

    def test_quote_reuses_prices_cached_by_earlier_lookups(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        pricing = priced_shop(connection, clock).pricing
        pricing.price_of("CHAIR-OAK-L", "EUR")

        pricing.quote([("CHAIR-OAK-L", 2), ("LAMP-BRASS", 1)], "EUR")

        assert pricing.cache_stats == CacheStats(hits=1, misses=2)

    def test_cached_prices_still_follow_list_periods_as_time_passes(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        pricing = priced_shop(connection, clock).pricing
        pricing.create_price_list(
            "FLASH", "Flash sale", "EUR", 1, START + timedelta(hours=1), START + timedelta(hours=2)
        )
        pricing.set_price("FLASH", "CHAIR-OAK-L", eur(3990))

        before = pricing.price_of("CHAIR-OAK-L", "EUR")
        clock.advance(timedelta(hours=1))
        during = pricing.price_of("CHAIR-OAK-L", "EUR")
        clock.advance(timedelta(hours=1))
        after = pricing.price_of("CHAIR-OAK-L", "EUR")

        assert (before, during, after) == (eur(4990), eur(3990), eur(4990))
        assert pricing.cache_stats == CacheStats(hits=2, misses=1)


class TestInvalidation:
    def test_set_price_makes_new_price_visible_at_once_and_keeps_other_items_cached(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        pricing = priced_shop(connection, clock).pricing
        pricing.price_of("CHAIR-OAK-L", "EUR")
        pricing.price_of("LAMP-BRASS", "EUR")

        pricing.set_price("BASE", "CHAIR-OAK-L", eur(5190))

        assert pricing.price_of("CHAIR-OAK-L", "EUR") == eur(5190)
        assert pricing.price_of("LAMP-BRASS", "EUR") == eur(1290)
        assert pricing.cache_stats == CacheStats(hits=1, misses=3)

    def test_price_change_by_another_instance_is_visible_after_its_event_is_handled(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        shop = priced_shop(connection, clock)
        other = PricingService(connection, clock, shop.catalog)
        shop.pricing.price_of("CHAIR-OAK-L", "EUR")

        other.set_price("BASE", "CHAIR-OAK-L", eur(5190))
        stale = shop.pricing.price_of("CHAIR-OAK-L", "EUR")
        shop.pricing.handle_event(last_event(connection, "pricing.price_changed"))
        fresh = shop.pricing.price_of("CHAIR-OAK-L", "EUR")

        assert (stale, fresh) == (eur(4990), eur(5190))

    def test_bundle_change_is_visible_after_its_event_is_handled(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        shop = priced_shop(connection, clock)
        shop.pricing.price_of("SET-ROOM", "EUR")

        shop.catalog.change_bundle_components("SET-PAIR", parts(CHAIR_OAK_L=1, LAMP_BRASS=1))
        stale = shop.pricing.price_of("SET-ROOM", "EUR")
        shop.pricing.handle_event(last_event(connection, "catalog.bundle_changed"))
        fresh = shop.pricing.price_of("SET-ROOM", "EUR")

        assert stale == eur(3 * 11270 + 4 * 3725)
        assert fresh == eur(3 * 6280 + 4 * 3725)

    def test_handle_event_keeps_cache_for_unrelated_events(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        shop = priced_shop(connection, clock)
        shop.pricing.price_of("SET-PAIR", "EUR")
        shop.catalog.define_bundle("SET-DUO", "Duo", "CHAIRS", parts(CHAIR_OAK_L=2))

        shop.pricing.handle_event(last_event(connection, "catalog.bundle_defined"))
        shop.pricing.handle_event(last_event(connection, "catalog.variant_added"))
        shop.pricing.price_of("SET-PAIR", "EUR")

        assert shop.pricing.cache_stats == CacheStats(hits=4, misses=4)
