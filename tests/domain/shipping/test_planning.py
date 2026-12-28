from datetime import UTC, date, datetime, time, timedelta, timezone

import pytest

from order_fulfillment.domain.common import Money
from order_fulfillment.domain.shipping import (
    BusinessCalendar,
    DeliveryZone,
    DispatchPoint,
    InvalidShippingSetupError,
    Lane,
    NoRouteError,
    PackedUnit,
    ParcelPlan,
    ParcelTooHeavyError,
    ParcelWeight,
    Route,
    ShippingSetup,
    WeightBracket,
    parse_tariff,
    plan_parcel,
)

MONDAY = datetime(2026, 3, 2, 9, 30, tzinfo=UTC)
UNITS = {"CHAIR": PackedUnit(7400, 86_400_000), "LAMP": PackedUnit(900, 16_400_000)}
ORIGIN = DispatchPoint("BER", "H-BER", "Europe/Berlin", time(15, 0))
SOUTH = DeliveryZone("DE-SOUTH", "South", "H-MUC", 2)


def eur(cents: int) -> Money:
    return Money(cents, "EUR")


def setup(holidays: tuple[date, ...] = ()) -> ShippingSetup:
    lanes = [
        Lane("H-BER", "H-LEJ", eur(250), 1),
        Lane("H-LEJ", "H-MUC", eur(300), 2),
        Lane("H-BER", "H-MUC", eur(690), 1),
    ]
    tariff = parse_tariff(
        [WeightBracket(2000, eur(490)), WeightBracket(10000, eur(890)), WeightBracket(31500, eur(1590))], "EUR"
    )
    return ShippingSetup(lanes, tariff, BusinessCalendar(holidays))


class TestDeliveryZone:
    def test_zone_keeps_its_hub_and_delivery_days(self) -> None:
        assert (SOUTH.hub_code, SOUTH.delivery_days) == ("H-MUC", 2)

    @pytest.mark.parametrize(
        ("changes", "message"),
        [
            ({"code": "de-south"}, "invalid zone code"),
            ({"name": ""}, "zone name"),
            ({"delivery_days": 0}, "delivery days"),
            ({"delivery_days": True}, "delivery days"),
        ],
    )
    def test_zone_raises_invalid_setup_when_a_field_is_invalid(self, changes: dict[str, object], message: str) -> None:
        fields: dict[str, object] = {"code": "DE-SOUTH", "name": "South", "hub_code": "H-MUC", "delivery_days": 2}
        fields.update(changes)
        with pytest.raises(InvalidShippingSetupError, match=message):
            DeliveryZone(**fields)  # type: ignore[arg-type]


class TestDispatchPoint:
    def test_dispatch_point_resolves_its_time_zone(self) -> None:
        assert str(ORIGIN.zone_info) == "Europe/Berlin"

    @pytest.mark.parametrize("name", ["Europe/Atlantis", "", "../etc"])
    def test_dispatch_point_raises_invalid_setup_when_time_zone_is_unknown(self, name: str) -> None:
        with pytest.raises(InvalidShippingSetupError, match="unknown time zone"):
            DispatchPoint("BER", "H-BER", name, time(15, 0))

    def test_dispatch_point_raises_invalid_setup_when_cutoff_carries_a_time_zone(self) -> None:
        with pytest.raises(InvalidShippingSetupError, match="wall-clock"):
            DispatchPoint("BER", "H-BER", "Europe/Berlin", time(15, 0, tzinfo=timezone(timedelta(hours=1))))


class TestPlanParcel:
    def test_plan_parcel_prices_tariff_and_cheapest_route_and_schedules_delivery(self) -> None:
        plan = plan_parcel({"LAMP": 2}, UNITS, ORIGIN, SOUTH, setup(), MONDAY)

        assert plan == ParcelPlan(
            warehouse_code="BER",
            zone_code="DE-SOUTH",
            items=(("LAMP", 2),),
            weight=ParcelWeight(1800, 6560),
            route=Route(("H-BER", "H-LEJ", "H-MUC"), eur(550), 3),
            cost=eur(1440),
            dispatch_date=date(2026, 3, 2),
            delivery_date=date(2026, 3, 9),
        )

    def test_plan_parcel_lists_items_by_sku(self) -> None:
        plan = plan_parcel({"LAMP": 1, "CHAIR": 1}, UNITS, ORIGIN, SOUTH, setup(), MONDAY - timedelta(hours=1))

        assert plan.items == (("CHAIR", 1), ("LAMP", 1))

    def test_plan_parcel_counts_delivery_days_from_the_dispatch_date_and_skips_holidays(self) -> None:
        after_cutoff = MONDAY.replace(hour=14)

        plan = plan_parcel({"LAMP": 1}, UNITS, ORIGIN, SOUTH, setup((date(2026, 3, 5),)), after_cutoff)

        assert (plan.dispatch_date, plan.delivery_date) == (date(2026, 3, 3), date(2026, 3, 11))

    def test_plan_parcel_needs_only_the_last_mile_when_zone_is_at_the_origin_hub(self) -> None:
        east = DeliveryZone("DE-EAST", "East", "H-BER", 1)

        plan = plan_parcel({"LAMP": 1}, UNITS, ORIGIN, east, setup(), MONDAY)

        assert (plan.route, plan.cost, plan.delivery_date) == (Route(("H-BER",), eur(0), 0), eur(890), date(2026, 3, 3))

    def test_plan_parcel_raises_parcel_too_heavy_when_chargeable_weight_exceeds_the_tariff(self) -> None:
        with pytest.raises(ParcelTooHeavyError) as raised:
            plan_parcel({"CHAIR": 2}, UNITS, ORIGIN, SOUTH, setup(), MONDAY)

        assert raised.value.chargeable_grams == 34560

    def test_plan_parcel_raises_no_route_when_zone_hub_cannot_be_reached(self) -> None:
        north = DeliveryZone("DE-NORTH", "North", "H-HAM", 1)

        with pytest.raises(NoRouteError):
            plan_parcel({"LAMP": 1}, UNITS, ORIGIN, north, setup(), MONDAY)
