import sqlite3
from datetime import UTC, date, datetime, time

import pytest

from order_fulfillment.domain.common import CurrencyMismatchError, FixedClock, Money, SequentialIdGenerator
from order_fulfillment.domain.inventory import UnknownWarehouseError
from order_fulfillment.domain.shipping import (
    DeliveryZone,
    DispatchPoint,
    DuplicateHolidayError,
    DuplicateHubError,
    DuplicateZoneError,
    Holiday,
    Hub,
    InvalidShippingSetupError,
    Lane,
    NoRouteError,
    ParcelTooHeavyError,
    Route,
    Tariff,
    TariffNotConfiguredError,
    UnknownHubError,
    UnknownZoneError,
    WarehouseNotConnectedError,
    WeightBracket,
)
from order_fulfillment.services.inventory import InventoryService
from order_fulfillment.services.shipping import ShippingService
from tests.services.orders_support import order_shop
from tests.services.pricing_support import priced_shop
from tests.services.shipping_support import EASTER_MONDAY, GOOD_FRIDAY, TARIFF, eur


@pytest.fixture
def shipping(connection: sqlite3.Connection, clock: FixedClock) -> ShippingService:
    return order_shop(connection, clock).shipping


def bare_service(connection: sqlite3.Connection, clock: FixedClock) -> ShippingService:
    """A shipping service for warehouse BER without any network."""
    shop = priced_shop(connection, clock)
    inventory = InventoryService(connection, clock, SequentialIdGenerator("res"))
    inventory.add_warehouse("BER", "Berlin", 1)
    return ShippingService(connection, clock, shop.catalog, inventory)


class TestHubs:
    def test_add_hub_stores_hub_and_lists_hubs_by_code(self, connection: sqlite3.Connection, clock: FixedClock) -> None:
        service = bare_service(connection, clock)

        assert service.add_hub("H-MUC", "München") == Hub("H-MUC", "München")
        service.add_hub("H-BER", "Berlin")

        assert service.list_hubs() == [Hub("H-BER", "Berlin"), Hub("H-MUC", "München")]

    def test_add_hub_raises_duplicate_and_keeps_the_first_hub(self, shipping: ShippingService) -> None:
        with pytest.raises(DuplicateHubError) as raised:
            shipping.add_hub("H-BER", "Berlin-Süd")

        assert raised.value.hub_code == "H-BER"
        assert Hub("H-BER", "Berlin") in shipping.list_hubs()

    def test_add_hub_raises_invalid_setup_when_code_is_malformed(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        service = bare_service(connection, clock)

        with pytest.raises(InvalidShippingSetupError):
            service.add_hub("h ber", "Berlin")

        assert service.list_hubs() == []


class TestLanes:
    def test_set_lane_replaces_cost_and_days_of_an_existing_lane(self, shipping: ShippingService) -> None:
        lane = shipping.set_lane("H-BER", "H-MUC", eur(450), 1)

        assert lane == Lane("H-BER", "H-MUC", eur(450), 1)
        assert [lane for lane in shipping.list_lanes() if lane.origin == "H-BER"] == [
            Lane("H-BER", "H-HAM", eur(400), 1),
            Lane("H-BER", "H-LEJ", eur(250), 1),
            Lane("H-BER", "H-MUC", eur(450), 1),
        ]

    @pytest.mark.parametrize(("origin", "destination"), [("H-XXX", "H-MUC"), ("H-BER", "H-XXX")])
    def test_set_lane_raises_unknown_hub_and_stores_nothing_when_a_hub_does_not_exist(
        self, shipping: ShippingService, origin: str, destination: str
    ) -> None:
        lanes = shipping.list_lanes()

        with pytest.raises(UnknownHubError) as raised:
            shipping.set_lane(origin, destination, eur(450), 1)

        assert raised.value.hub_code == "H-XXX"
        assert shipping.list_lanes() == lanes

    def test_set_lane_raises_currency_mismatch_when_cost_is_not_in_the_shop_currency(
        self, shipping: ShippingService
    ) -> None:
        with pytest.raises(CurrencyMismatchError):
            shipping.set_lane("H-BER", "H-MUC", Money(450, "USD"), 1)

    def test_route_returns_the_cheapest_route_between_two_hubs(self, shipping: ShippingService) -> None:
        assert shipping.route("H-HAM", "H-MUC") == Route(("H-HAM", "H-FRA", "H-MUC"), eur(630), 2)

    def test_route_follows_a_cheaper_lane_once_it_is_set(self, shipping: ShippingService) -> None:
        shipping.set_lane("H-BER", "H-MUC", eur(549), 3)

        assert shipping.route("H-BER", "H-MUC") == Route(("H-BER", "H-MUC"), eur(549), 3)

    def test_route_raises_no_route_when_lanes_do_not_lead_to_the_hub(self, shipping: ShippingService) -> None:
        with pytest.raises(NoRouteError):
            shipping.route("H-MUC", "H-BER")

    def test_route_raises_unknown_hub_when_hub_does_not_exist(self, shipping: ShippingService) -> None:
        with pytest.raises(UnknownHubError):
            shipping.route("H-BER", "H-KOE")


class TestDispatchPoints:
    def test_connect_warehouse_replaces_hub_time_zone_and_cutoff(self, shipping: ShippingService) -> None:
        point = shipping.connect_warehouse("HAM", "H-BER", "Europe/Lisbon", time(12, 30))

        assert point == DispatchPoint("HAM", "H-BER", "Europe/Lisbon", time(12, 30))
        assert shipping.list_dispatch_points() == [
            DispatchPoint("BER", "H-BER", "Europe/Berlin", time(15, 0)),
            DispatchPoint("HAM", "H-BER", "Europe/Lisbon", time(12, 30)),
        ]

    def test_connect_warehouse_raises_unknown_warehouse_when_warehouse_does_not_exist(
        self, shipping: ShippingService
    ) -> None:
        with pytest.raises(UnknownWarehouseError):
            shipping.connect_warehouse("MUC", "H-MUC", "Europe/Berlin", time(15, 0))

    def test_connect_warehouse_raises_unknown_hub_and_keeps_the_old_connection(self, shipping: ShippingService) -> None:
        with pytest.raises(UnknownHubError):
            shipping.connect_warehouse("BER", "H-KOE", "Europe/Berlin", time(15, 0))

        assert shipping.list_dispatch_points()[0] == DispatchPoint("BER", "H-BER", "Europe/Berlin", time(15, 0))

    def test_connect_warehouse_raises_invalid_setup_when_time_zone_is_unknown(self, shipping: ShippingService) -> None:
        with pytest.raises(InvalidShippingSetupError, match="time zone"):
            shipping.connect_warehouse("BER", "H-BER", "Europe/Gotham", time(15, 0))


class TestZones:
    def test_add_zone_stores_zone_and_lists_zones_by_code(self, shipping: ShippingService) -> None:
        zone = shipping.add_zone("DE-WEST", "West", "H-FRA", 1)

        assert zone == DeliveryZone("DE-WEST", "West", "H-FRA", 1)
        assert [z.code for z in shipping.list_zones()] == ["DE-EAST", "DE-NORTH", "DE-SOUTH", "DE-WEST"]
        assert shipping.get_zone("DE-WEST") == zone

    def test_add_zone_raises_duplicate_when_code_is_taken(self, shipping: ShippingService) -> None:
        with pytest.raises(DuplicateZoneError) as raised:
            shipping.add_zone("DE-EAST", "Ost", "H-LEJ", 2)

        assert raised.value.zone_code == "DE-EAST"
        assert shipping.get_zone("DE-EAST") == DeliveryZone("DE-EAST", "East", "H-BER", 1)

    def test_add_zone_raises_unknown_hub_and_stores_nothing_when_hub_does_not_exist(
        self, shipping: ShippingService
    ) -> None:
        with pytest.raises(UnknownHubError):
            shipping.add_zone("DE-WEST", "West", "H-KOE", 1)

        with pytest.raises(UnknownZoneError):
            shipping.get_zone("DE-WEST")

    def test_get_zone_raises_unknown_zone_when_code_does_not_exist(self, shipping: ShippingService) -> None:
        with pytest.raises(UnknownZoneError) as raised:
            shipping.get_zone("AT-VIE")

        assert raised.value.zone_code == "AT-VIE"


class TestTariffAndHolidays:
    def test_tariff_raises_not_configured_before_a_tariff_is_set(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        with pytest.raises(TariffNotConfiguredError):
            bare_service(connection, clock).tariff()

    def test_set_tariff_replaces_the_price_list_ordered_by_weight(self, shipping: ShippingService) -> None:
        tariff = shipping.set_tariff([WeightBracket(50000, eur(2900)), WeightBracket(5000, eur(690))])

        assert tariff == Tariff((WeightBracket(5000, eur(690)), WeightBracket(50000, eur(2900))))
        assert shipping.tariff() == tariff

    def test_set_tariff_raises_invalid_setup_and_keeps_the_old_tariff_when_prices_are_in_another_currency(
        self, shipping: ShippingService
    ) -> None:
        with pytest.raises(InvalidShippingSetupError):
            shipping.set_tariff([WeightBracket(5000, Money(690, "USD"))])

        assert shipping.tariff() == Tariff(tuple(TARIFF))

    def test_add_holiday_stores_holiday_and_lists_holidays_by_day(self, shipping: ShippingService) -> None:
        shipping.add_holiday(date(2026, 1, 1), "New Year")

        assert shipping.list_holidays() == [
            Holiday(date(2026, 1, 1), "New Year"),
            Holiday(GOOD_FRIDAY, "Good Friday"),
            Holiday(EASTER_MONDAY, "Easter Monday"),
        ]

    def test_add_holiday_raises_duplicate_when_day_is_a_holiday_already(self, shipping: ShippingService) -> None:
        with pytest.raises(DuplicateHolidayError) as raised:
            shipping.add_holiday(GOOD_FRIDAY, "Karfreitag")

        assert raised.value.day == "2026-04-03"


class TestPlanParcel:
    def test_plan_parcel_uses_catalog_weights_and_dimensions(self, shipping: ShippingService) -> None:
        plan = shipping.plan_parcel("BER", {"CHAIR-OAK-L": 1, "LAMP-BRASS": 2}, "DE-EAST")

        assert (plan.weight.actual_grams, plan.weight.volumetric_grams) == (9200, 23840)
        assert (plan.route, plan.cost) == (Route(("H-BER",), eur(0), 0), eur(1590))

    def test_plan_parcel_skips_holidays_when_parcel_is_handed_over_before_easter(
        self, shipping: ShippingService, clock: FixedClock
    ) -> None:
        clock.set(datetime(2026, 4, 2, 14, 0, tzinfo=UTC))

        plan = shipping.plan_parcel("BER", {"LAMP-BRASS": 1}, "DE-EAST")

        assert (plan.dispatch_date, plan.delivery_date) == (date(2026, 4, 7), date(2026, 4, 8))

    def test_plan_parcel_raises_warehouse_not_connected_when_warehouse_has_no_hub(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        service = bare_service(connection, clock)

        with pytest.raises(WarehouseNotConnectedError) as raised:
            service.plan_parcel("BER", {"LAMP-BRASS": 1}, "DE-EAST")

        assert raised.value.warehouse_code == "BER"

    def test_plan_parcel_raises_unknown_zone_when_zone_does_not_exist(self, shipping: ShippingService) -> None:
        with pytest.raises(UnknownZoneError):
            shipping.plan_parcel("BER", {"LAMP-BRASS": 1}, "AT-VIE")

    def test_plan_parcel_raises_parcel_too_heavy_when_no_bracket_fits(self, shipping: ShippingService) -> None:
        with pytest.raises(ParcelTooHeavyError):
            shipping.plan_parcel("BER", {"CHAIR-OAK-L": 6}, "DE-EAST")
