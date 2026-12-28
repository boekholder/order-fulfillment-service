from __future__ import annotations

from datetime import date, time
from typing import Annotated

from fastapi import APIRouter, Depends, Request, status
from pydantic import BaseModel, StrictInt, StrictStr

from order_fulfillment.api.money import MoneyModel
from order_fulfillment.domain.shipping import (
    DeliveryZone,
    DispatchPoint,
    Holiday,
    Hub,
    Lane,
    Route,
    Tariff,
    WeightBracket,
)
from order_fulfillment.services.shipping import ShippingService

router = APIRouter(tags=["shipping"])


def get_shipping_service(request: Request) -> ShippingService:
    service: ShippingService = request.app.state.services.shipping
    return service


Service = Annotated[ShippingService, Depends(get_shipping_service)]


class HubModel(BaseModel):
    code: StrictStr
    name: StrictStr

    @classmethod
    def of(cls, hub: Hub) -> HubModel:
        return cls(code=hub.code, name=hub.name)


class LaneIn(BaseModel):
    cost: MoneyModel
    transit_days: StrictInt


class LaneOut(BaseModel):
    origin: str
    destination: str
    cost: MoneyModel
    transit_days: int

    @classmethod
    def of(cls, lane: Lane) -> LaneOut:
        return cls(
            origin=lane.origin,
            destination=lane.destination,
            cost=MoneyModel.of(lane.cost),
            transit_days=lane.transit_days,
        )


class DispatchPointIn(BaseModel):
    hub_code: StrictStr
    time_zone: StrictStr
    cutoff: time


class DispatchPointOut(BaseModel):
    warehouse_code: str
    hub_code: str
    time_zone: str
    cutoff: time

    @classmethod
    def of(cls, point: DispatchPoint) -> DispatchPointOut:
        return cls(
            warehouse_code=point.warehouse_code,
            hub_code=point.hub_code,
            time_zone=point.time_zone,
            cutoff=point.cutoff,
        )


class ZoneModel(BaseModel):
    code: StrictStr
    name: StrictStr
    hub_code: StrictStr
    delivery_days: StrictInt

    @classmethod
    def of(cls, zone: DeliveryZone) -> ZoneModel:
        return cls(code=zone.code, name=zone.name, hub_code=zone.hub_code, delivery_days=zone.delivery_days)


class BracketModel(BaseModel):
    max_grams: StrictInt
    price: MoneyModel


class TariffModel(BaseModel):
    brackets: list[BracketModel]

    @classmethod
    def of(cls, tariff: Tariff) -> TariffModel:
        return cls(
            brackets=[
                BracketModel(max_grams=bracket.max_grams, price=MoneyModel.of(bracket.price))
                for bracket in tariff.brackets
            ]
        )


class HolidayModel(BaseModel):
    day: date
    name: StrictStr

    @classmethod
    def of(cls, holiday: Holiday) -> HolidayModel:
        return cls(day=holiday.day, name=holiday.name)


class RouteOut(BaseModel):
    hubs: list[str]
    cost: MoneyModel
    transit_days: int

    @classmethod
    def of(cls, route: Route) -> RouteOut:
        return cls(hubs=list(route.hubs), cost=MoneyModel.of(route.cost), transit_days=route.transit_days)


@router.post("/shipping/hubs", status_code=status.HTTP_201_CREATED)
def add_hub(body: HubModel, service: Service) -> HubModel:
    return HubModel.of(service.add_hub(body.code, body.name))


@router.get("/shipping/hubs")
def list_hubs(service: Service) -> list[HubModel]:
    return [HubModel.of(hub) for hub in service.list_hubs()]


@router.put("/shipping/lanes/{origin}/{destination}")
def set_lane(origin: str, destination: str, body: LaneIn, service: Service) -> LaneOut:
    return LaneOut.of(service.set_lane(origin, destination, body.cost.to_money(), body.transit_days))


@router.get("/shipping/lanes")
def list_lanes(service: Service) -> list[LaneOut]:
    return [LaneOut.of(lane) for lane in service.list_lanes()]


@router.get("/shipping/routes")
def find_route(origin: str, destination: str, service: Service) -> RouteOut:
    return RouteOut.of(service.route(origin, destination))


@router.put("/warehouses/{warehouse_code}/dispatch")
def connect_warehouse(warehouse_code: str, body: DispatchPointIn, service: Service) -> DispatchPointOut:
    point = service.connect_warehouse(warehouse_code, body.hub_code, body.time_zone, body.cutoff)
    return DispatchPointOut.of(point)


@router.get("/shipping/dispatch-points")
def list_dispatch_points(service: Service) -> list[DispatchPointOut]:
    return [DispatchPointOut.of(point) for point in service.list_dispatch_points()]


@router.post("/shipping/zones", status_code=status.HTTP_201_CREATED)
def add_zone(body: ZoneModel, service: Service) -> ZoneModel:
    return ZoneModel.of(service.add_zone(body.code, body.name, body.hub_code, body.delivery_days))


@router.get("/shipping/zones")
def list_zones(service: Service) -> list[ZoneModel]:
    return [ZoneModel.of(zone) for zone in service.list_zones()]


@router.put("/shipping/tariff")
def set_tariff(body: TariffModel, service: Service) -> TariffModel:
    brackets = [WeightBracket(bracket.max_grams, bracket.price.to_money()) for bracket in body.brackets]
    return TariffModel.of(service.set_tariff(brackets))


@router.get("/shipping/tariff")
def get_tariff(service: Service) -> TariffModel:
    return TariffModel.of(service.tariff())


@router.post("/shipping/holidays", status_code=status.HTTP_201_CREATED)
def add_holiday(body: HolidayModel, service: Service) -> HolidayModel:
    return HolidayModel.of(service.add_holiday(body.day, body.name))


@router.get("/shipping/holidays")
def list_holidays(service: Service) -> list[HolidayModel]:
    return [HolidayModel.of(holiday) for holiday in service.list_holidays()]
