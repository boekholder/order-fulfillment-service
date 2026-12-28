import sqlite3
from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta

import pytest

from order_fulfillment.domain.common import Money
from order_fulfillment.domain.inventory import Reservation, ReservationLine, Warehouse
from order_fulfillment.domain.orders import LinePart, Order, OrderLine, OrderStatus
from order_fulfillment.domain.shipping import (
    DeliveryZone,
    DispatchPoint,
    Holiday,
    Hub,
    Lane,
    ParcelWeight,
    Shipment,
    ShipmentLine,
    ShipmentStatus,
    Tariff,
    WeightBracket,
)
from order_fulfillment.persistence.inventory import ReservationRepository, WarehouseRepository
from order_fulfillment.persistence.orders import OrderRepository
from order_fulfillment.persistence.shipments import ShipmentRepository
from order_fulfillment.persistence.shipping import (
    DispatchPointRepository,
    HolidayRepository,
    HubRepository,
    LaneRepository,
    TariffRepository,
    ZoneRepository,
)

NOW = datetime(2026, 3, 2, 9, 30, tzinfo=UTC)


def eur(cents: int) -> Money:
    return Money(cents, "EUR")


@pytest.fixture
def hubs(connection: sqlite3.Connection) -> HubRepository:
    repository = HubRepository(connection)
    for code, name in (("H-MUC", "München"), ("H-BER", "Berlin"), ("H-FRA", "Frankfurt")):
        repository.add(Hub(code, name))
    return repository


class TestNetworkRepositories:
    def test_hubs_are_listed_by_code_and_found_by_code(self, hubs: HubRepository) -> None:
        assert [hub.code for hub in hubs.list_all()] == ["H-BER", "H-FRA", "H-MUC"]
        assert hubs.get("H-MUC") == Hub("H-MUC", "München")
        assert hubs.get("H-HAM") is None

    def test_put_lane_adds_lanes_and_lists_them_by_origin_and_destination(
        self, connection: sqlite3.Connection, hubs: HubRepository
    ) -> None:
        lanes = LaneRepository(connection)
        lanes.put(Lane("H-FRA", "H-MUC", eur(280), 1))
        lanes.put(Lane("H-BER", "H-MUC", eur(690), 2))
        lanes.put(Lane("H-BER", "H-FRA", eur(450), 1))

        assert lanes.list_all() == [
            Lane("H-BER", "H-FRA", eur(450), 1),
            Lane("H-BER", "H-MUC", eur(690), 2),
            Lane("H-FRA", "H-MUC", eur(280), 1),
        ]

    def test_put_lane_replaces_cost_and_days_of_the_lane_between_the_same_hubs_only(
        self, connection: sqlite3.Connection, hubs: HubRepository
    ) -> None:
        lanes = LaneRepository(connection)
        lanes.put(Lane("H-BER", "H-MUC", eur(690), 2))
        lanes.put(Lane("H-MUC", "H-BER", eur(700), 2))

        lanes.put(Lane("H-BER", "H-MUC", eur(590), 1))

        assert lanes.list_all() == [Lane("H-BER", "H-MUC", eur(590), 1), Lane("H-MUC", "H-BER", eur(700), 2)]

    def test_schema_rejects_lane_to_an_unknown_hub(self, connection: sqlite3.Connection, hubs: HubRepository) -> None:
        with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
            LaneRepository(connection).put(Lane("H-BER", "H-HAM", eur(400), 1))

    def test_put_dispatch_point_stores_and_replaces_the_connection_of_a_warehouse(
        self, connection: sqlite3.Connection, hubs: HubRepository
    ) -> None:
        WarehouseRepository(connection).add(Warehouse("BER", "Berlin", 1))
        points = DispatchPointRepository(connection)
        points.put(DispatchPoint("BER", "H-BER", "Europe/Berlin", time(15, 0)))

        points.put(DispatchPoint("BER", "H-FRA", "Europe/Lisbon", time(13, 45, 30)))

        assert points.get("BER") == DispatchPoint("BER", "H-FRA", "Europe/Lisbon", time(13, 45, 30))
        assert points.list_all() == [DispatchPoint("BER", "H-FRA", "Europe/Lisbon", time(13, 45, 30))]
        assert points.get("HAM") is None

    def test_zones_are_listed_by_code_and_found_by_code(
        self, connection: sqlite3.Connection, hubs: HubRepository
    ) -> None:
        zones = ZoneRepository(connection)
        zones.add(DeliveryZone("DE-SOUTH", "South", "H-MUC", 2))
        zones.add(DeliveryZone("DE-EAST", "East", "H-BER", 1))

        assert [zone.code for zone in zones.list_all()] == ["DE-EAST", "DE-SOUTH"]
        assert zones.get("DE-SOUTH") == DeliveryZone("DE-SOUTH", "South", "H-MUC", 2)
        assert zones.get("DE-WEST") is None

    def test_tariff_replace_swaps_the_whole_price_list(self, connection: sqlite3.Connection) -> None:
        tariffs = TariffRepository(connection)
        assert tariffs.get() is None
        tariffs.replace(Tariff((WeightBracket(1000, eur(390)), WeightBracket(5000, eur(690)))))

        tariffs.replace(Tariff((WeightBracket(2000, eur(490)), WeightBracket(31500, eur(1590)))))

        assert tariffs.get() == Tariff((WeightBracket(2000, eur(490)), WeightBracket(31500, eur(1590))))

    def test_holidays_are_listed_by_day_and_found_by_day(self, connection: sqlite3.Connection) -> None:
        holidays = HolidayRepository(connection)
        holidays.add(Holiday(date(2026, 12, 25), "Christmas"))
        holidays.add(Holiday(date(2026, 4, 3), "Good Friday"))

        assert holidays.list_all() == [
            Holiday(date(2026, 4, 3), "Good Friday"),
            Holiday(date(2026, 12, 25), "Christmas"),
        ]
        assert holidays.get(date(2026, 12, 25)) == Holiday(date(2026, 12, 25), "Christmas")
        assert holidays.get(date(2026, 12, 24)) is None


def shipment(shipment_id: str, warehouse_code: str, dispatched_at: datetime = NOW) -> Shipment:
    return Shipment(
        id=shipment_id,
        order_id="ord-1",
        warehouse_code=warehouse_code,
        zone_code="DE-SOUTH",
        status=ShipmentStatus.IN_TRANSIT,
        lines=(ShipmentLine("LAMP-BRASS", 9), ShipmentLine("CHAIR-OAK-L", 2)),
        weight=ParcelWeight(22900, 64080),
        route=("H-FRA", "H-BER", "H-MUC"),
        cost=eur(4530),
        dispatched_at=dispatched_at,
        dispatch_date=date(2026, 3, 2),
        promised_date=date(2026, 3, 6),
    )


class TestShipmentRepository:
    @pytest.fixture
    def shipments(self, connection: sqlite3.Connection, hubs: HubRepository) -> ShipmentRepository:
        warehouses = WarehouseRepository(connection)
        warehouses.add(Warehouse("BER", "Berlin", 1))
        warehouses.add(Warehouse("HAM", "Hamburg", 2))
        ZoneRepository(connection).add(DeliveryZone("DE-SOUTH", "South", "H-MUC", 2))
        line = ReservationLine("LAMP-BRASS", "BER", 9)
        ReservationRepository(connection).add(Reservation.create("res-1", "ord-1", [line], NOW, timedelta(minutes=5)))
        order_line = OrderLine(
            1, "LAMP-BRASS", 9, eur(1290), eur(0), eur(0), 700, eur(813), (LinePart("LAMP-BRASS", 9),)
        )
        order = Order("ord-1", OrderStatus.PAID, "EUR", None, (order_line,), "res-1", "DE-SOUTH", NOW, NOW)
        OrderRepository(connection).add(order)
        return ShipmentRepository(connection)

    def test_get_restores_shipment_with_lines_and_route_in_their_order(self, shipments: ShipmentRepository) -> None:
        shipments.add(shipment("shp-1", "HAM"))

        assert shipments.get("shp-1") == shipment("shp-1", "HAM")
        assert shipments.get("shp-2") is None

    def test_update_records_the_delivery_of_the_given_shipment_only(self, shipments: ShipmentRepository) -> None:
        shipments.add(shipment("shp-1", "HAM"))
        shipments.add(shipment("shp-2", "BER"))
        delivered = shipment("shp-1", "HAM").deliver(NOW + timedelta(days=3))

        shipments.update(delivered)

        assert shipments.get("shp-1") == delivered
        assert shipments.get("shp-2") == shipment("shp-2", "BER")

    def test_for_order_lists_shipments_in_dispatch_order(self, shipments: ShipmentRepository) -> None:
        shipments.add(shipment("shp-2", "HAM", NOW + timedelta(hours=1)))
        shipments.add(shipment("shp-1", "BER", NOW + timedelta(hours=2)))

        assert [s.id for s in shipments.for_order("ord-1")] == ["shp-2", "shp-1"]
        assert shipments.for_order("ord-2") == []

    def test_schema_rejects_a_second_shipment_from_the_same_warehouse_for_one_order(
        self, shipments: ShipmentRepository
    ) -> None:
        shipments.add(shipment("shp-1", "HAM"))

        with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"):
            shipments.add(shipment("shp-2", "HAM"))

    def test_schema_rejects_a_delivered_shipment_without_delivery_time(self, shipments: ShipmentRepository) -> None:
        with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
            shipments.add(replace(shipment("shp-1", "HAM"), status=ShipmentStatus.DELIVERED))
