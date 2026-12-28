from __future__ import annotations

import sqlite3
from collections.abc import Mapping, Sequence
from datetime import date, time

from order_fulfillment.domain.common import Clock, CurrencyMismatchError, Money
from order_fulfillment.domain.shipping import (
    BusinessCalendar,
    DeliveryZone,
    DispatchPoint,
    DuplicateHolidayError,
    DuplicateHubError,
    DuplicateZoneError,
    Holiday,
    Hub,
    Lane,
    PackedUnit,
    ParcelPlan,
    Route,
    ShippingSetup,
    Tariff,
    TariffNotConfiguredError,
    UnknownHubError,
    UnknownZoneError,
    WarehouseNotConnectedError,
    WeightBracket,
    cheapest_route,
    parse_tariff,
    plan_parcel,
)
from order_fulfillment.persistence.database import transaction
from order_fulfillment.persistence.shipping import (
    DispatchPointRepository,
    HolidayRepository,
    HubRepository,
    LaneRepository,
    TariffRepository,
    ZoneRepository,
)
from order_fulfillment.services.catalog import CatalogService
from order_fulfillment.services.inventory import InventoryService


class ShippingService:
    """The carrier network, its prices and its calendar, and the planning of parcels through it.

    All carrier prices are in one currency, the shop's ``currency``. Each writing method is one transaction.
    """

    def __init__(
        self,
        connection: sqlite3.Connection,
        clock: Clock,
        catalog: CatalogService,
        inventory: InventoryService,
        currency: str = "EUR",
    ) -> None:
        self._connection = connection
        self._clock = clock
        self._catalog = catalog
        self._inventory = inventory
        self._currency = currency
        self._hubs = HubRepository(connection)
        self._lanes = LaneRepository(connection)
        self._dispatch_points = DispatchPointRepository(connection)
        self._zones = ZoneRepository(connection)
        self._tariffs = TariffRepository(connection)
        self._holidays = HolidayRepository(connection)

    def add_hub(self, code: str, name: str) -> Hub:
        hub = Hub(code, name)
        with transaction(self._connection):
            if self._hubs.get(code) is not None:
                raise DuplicateHubError(code)
            self._hubs.add(hub)
        return hub

    def list_hubs(self) -> list[Hub]:
        return self._hubs.list_all()

    def set_lane(self, origin: str, destination: str, cost: Money, transit_days: int) -> Lane:
        """Opens a lane between two hubs, or changes its cost and transit time if it exists already."""
        if cost.currency != self._currency:
            raise CurrencyMismatchError(self._currency, cost.currency)
        lane = Lane(origin, destination, cost, transit_days)
        with transaction(self._connection):
            self._require_hub(origin)
            self._require_hub(destination)
            self._lanes.put(lane)
        return lane

    def list_lanes(self) -> list[Lane]:
        return self._lanes.list_all()

    def connect_warehouse(self, warehouse_code: str, hub_code: str, time_zone: str, cutoff: time) -> DispatchPoint:
        """Sets the hub a warehouse hands its parcels to and the local time of the daily collection."""
        point = DispatchPoint(warehouse_code, hub_code, time_zone, cutoff)
        with transaction(self._connection):
            self._inventory.get_warehouse(warehouse_code)
            self._require_hub(hub_code)
            self._dispatch_points.put(point)
        return point

    def list_dispatch_points(self) -> list[DispatchPoint]:
        return self._dispatch_points.list_all()

    def add_zone(self, code: str, name: str, hub_code: str, delivery_days: int) -> DeliveryZone:
        zone = DeliveryZone(code, name, hub_code, delivery_days)
        with transaction(self._connection):
            if self._zones.get(code) is not None:
                raise DuplicateZoneError(code)
            self._require_hub(hub_code)
            self._zones.add(zone)
        return zone

    def get_zone(self, code: str) -> DeliveryZone:
        zone = self._zones.get(code)
        if zone is None:
            raise UnknownZoneError(code)
        return zone

    def list_zones(self) -> list[DeliveryZone]:
        return self._zones.list_all()

    def set_tariff(self, brackets: Sequence[WeightBracket]) -> Tariff:
        """Replaces the parcel price list as a whole."""
        tariff = parse_tariff(brackets, self._currency)
        with transaction(self._connection):
            self._tariffs.replace(tariff)
        return tariff

    def tariff(self) -> Tariff:
        tariff = self._tariffs.get()
        if tariff is None:
            raise TariffNotConfiguredError()
        return tariff

    def add_holiday(self, day: date, name: str) -> Holiday:
        holiday = Holiday(day, name)
        with transaction(self._connection):
            if self._holidays.get(day) is not None:
                raise DuplicateHolidayError(day.isoformat())
            self._holidays.add(holiday)
        return holiday

    def list_holidays(self) -> list[Holiday]:
        return self._holidays.list_all()

    def route(self, origin: str, destination: str) -> Route:
        """The cheapest way through the network between two hubs."""
        self._require_hub(origin)
        self._require_hub(destination)
        return cheapest_route(self._lanes.list_all(), origin, destination, self._currency)

    def plan_parcel(self, warehouse_code: str, items: Mapping[str, int], zone_code: str) -> ParcelPlan:
        """Plans a parcel with the given variants from a warehouse to a zone, as if it were handed over now."""
        origin = self._dispatch_points.get(warehouse_code)
        if origin is None:
            raise WarehouseNotConnectedError(warehouse_code)
        zone = self.get_zone(zone_code)
        units = {sku: self._packed_unit(sku) for sku in items}
        return plan_parcel(items, units, origin, zone, self._setup(), self._clock.now())

    def _setup(self) -> ShippingSetup:
        calendar = BusinessCalendar(holiday.day for holiday in self._holidays.list_all())
        return ShippingSetup(self._lanes.list_all(), self.tariff(), calendar)

    def _packed_unit(self, sku: str) -> PackedUnit:
        variant = self._catalog.get_variant(sku)
        return PackedUnit(variant.weight_grams, variant.dimensions.volume_mm3)

    def _require_hub(self, code: str) -> None:
        if self._hubs.get(code) is None:
            raise UnknownHubError(code)
