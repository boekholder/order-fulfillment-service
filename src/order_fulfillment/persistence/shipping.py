from __future__ import annotations

import sqlite3
from datetime import date, time

from order_fulfillment.domain.common import Money
from order_fulfillment.domain.shipping import (
    DeliveryZone,
    DispatchPoint,
    Holiday,
    Hub,
    Lane,
    Tariff,
    WeightBracket,
)


class HubRepository:
    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection

    def add(self, hub: Hub) -> None:
        self._connection.execute("INSERT INTO shipping_hubs (code, name) VALUES (?, ?)", (hub.code, hub.name))

    def get(self, code: str) -> Hub | None:
        row = self._connection.execute("SELECT code, name FROM shipping_hubs WHERE code = ?", (code,)).fetchone()
        return None if row is None else Hub(row["code"], row["name"])

    def list_all(self) -> list[Hub]:
        rows = self._connection.execute("SELECT code, name FROM shipping_hubs ORDER BY code")
        return [Hub(row["code"], row["name"]) for row in rows]


class LaneRepository:
    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection

    def put(self, lane: Lane) -> None:
        """Adds the lane or replaces the cost and transit time of the lane between the same hubs."""
        self._connection.execute(
            "INSERT INTO shipping_lanes (origin, destination, cost_cents, currency, transit_days) "
            "VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT (origin, destination) DO UPDATE SET "
            "cost_cents = excluded.cost_cents, currency = excluded.currency, transit_days = excluded.transit_days",
            (lane.origin, lane.destination, lane.cost.cents, lane.cost.currency, lane.transit_days),
        )

    def list_all(self) -> list[Lane]:
        rows = self._connection.execute(
            "SELECT origin, destination, cost_cents, currency, transit_days FROM shipping_lanes "
            "ORDER BY origin, destination"
        )
        return [
            Lane(row["origin"], row["destination"], Money(row["cost_cents"], row["currency"]), row["transit_days"])
            for row in rows
        ]


class DispatchPointRepository:
    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection

    def put(self, point: DispatchPoint) -> None:
        self._connection.execute(
            "INSERT INTO dispatch_points (warehouse_code, hub_code, time_zone, cutoff) VALUES (?, ?, ?, ?) "
            "ON CONFLICT (warehouse_code) DO UPDATE SET "
            "hub_code = excluded.hub_code, time_zone = excluded.time_zone, cutoff = excluded.cutoff",
            (point.warehouse_code, point.hub_code, point.time_zone, point.cutoff.isoformat()),
        )

    def get(self, warehouse_code: str) -> DispatchPoint | None:
        row = self._connection.execute(
            "SELECT warehouse_code, hub_code, time_zone, cutoff FROM dispatch_points WHERE warehouse_code = ?",
            (warehouse_code,),
        ).fetchone()
        return None if row is None else _to_dispatch_point(row)

    def list_all(self) -> list[DispatchPoint]:
        rows = self._connection.execute(
            "SELECT warehouse_code, hub_code, time_zone, cutoff FROM dispatch_points ORDER BY warehouse_code"
        )
        return [_to_dispatch_point(row) for row in rows]


class ZoneRepository:
    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection

    def add(self, zone: DeliveryZone) -> None:
        self._connection.execute(
            "INSERT INTO delivery_zones (code, name, hub_code, delivery_days) VALUES (?, ?, ?, ?)",
            (zone.code, zone.name, zone.hub_code, zone.delivery_days),
        )

    def get(self, code: str) -> DeliveryZone | None:
        row = self._connection.execute(
            "SELECT code, name, hub_code, delivery_days FROM delivery_zones WHERE code = ?", (code,)
        ).fetchone()
        return None if row is None else _to_zone(row)

    def list_all(self) -> list[DeliveryZone]:
        rows = self._connection.execute("SELECT code, name, hub_code, delivery_days FROM delivery_zones ORDER BY code")
        return [_to_zone(row) for row in rows]


class TariffRepository:
    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection

    def replace(self, tariff: Tariff) -> None:
        self._connection.execute("DELETE FROM tariff_brackets")
        self._connection.executemany(
            "INSERT INTO tariff_brackets (max_grams, price_cents, currency) VALUES (?, ?, ?)",
            [(bracket.max_grams, bracket.price.cents, bracket.price.currency) for bracket in tariff.brackets],
        )

    def get(self) -> Tariff | None:
        rows = self._connection.execute(
            "SELECT max_grams, price_cents, currency FROM tariff_brackets ORDER BY max_grams"
        ).fetchall()
        if not rows:
            return None
        return Tariff(
            tuple(WeightBracket(row["max_grams"], Money(row["price_cents"], row["currency"])) for row in rows)
        )


class HolidayRepository:
    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection

    def add(self, holiday: Holiday) -> None:
        self._connection.execute(
            "INSERT INTO shipping_holidays (day, name) VALUES (?, ?)", (holiday.day.isoformat(), holiday.name)
        )

    def get(self, day: date) -> Holiday | None:
        row = self._connection.execute(
            "SELECT day, name FROM shipping_holidays WHERE day = ?", (day.isoformat(),)
        ).fetchone()
        return None if row is None else Holiday(date.fromisoformat(row["day"]), row["name"])

    def list_all(self) -> list[Holiday]:
        rows = self._connection.execute("SELECT day, name FROM shipping_holidays ORDER BY day")
        return [Holiday(date.fromisoformat(row["day"]), row["name"]) for row in rows]


def _to_dispatch_point(row: sqlite3.Row) -> DispatchPoint:
    return DispatchPoint(row["warehouse_code"], row["hub_code"], row["time_zone"], time.fromisoformat(row["cutoff"]))


def _to_zone(row: sqlite3.Row) -> DeliveryZone:
    return DeliveryZone(row["code"], row["name"], row["hub_code"], row["delivery_days"])
