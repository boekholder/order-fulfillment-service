from __future__ import annotations

from datetime import date, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Request, status
from pydantic import BaseModel, StrictStr

from order_fulfillment.api.money import MoneyModel
from order_fulfillment.domain.shipping import ParcelPlan, ParcelWeight, Shipment
from order_fulfillment.services.shipments import ShipmentService

router = APIRouter(tags=["shipments"])


def get_shipment_service(request: Request) -> ShipmentService:
    service: ShipmentService = request.app.state.services.shipments
    return service


Service = Annotated[ShipmentService, Depends(get_shipment_service)]


class ItemOut(BaseModel):
    sku: str
    quantity: int


class WeightOut(BaseModel):
    actual_grams: int
    volumetric_grams: int
    chargeable_grams: int

    @classmethod
    def of(cls, weight: ParcelWeight) -> WeightOut:
        return cls(
            actual_grams=weight.actual_grams,
            volumetric_grams=weight.volumetric_grams,
            chargeable_grams=weight.chargeable_grams,
        )


class ParcelPlanOut(BaseModel):
    warehouse_code: str
    zone_code: str
    items: list[ItemOut]
    weight: WeightOut
    route: list[str]
    transit_days: int
    cost: MoneyModel
    dispatch_date: date
    delivery_date: date

    @classmethod
    def of(cls, plan: ParcelPlan) -> ParcelPlanOut:
        return cls(
            warehouse_code=plan.warehouse_code,
            zone_code=plan.zone_code,
            items=[ItemOut(sku=sku, quantity=quantity) for sku, quantity in plan.items],
            weight=WeightOut.of(plan.weight),
            route=list(plan.route.hubs),
            transit_days=plan.route.transit_days,
            cost=MoneyModel.of(plan.cost),
            dispatch_date=plan.dispatch_date,
            delivery_date=plan.delivery_date,
        )


class ShipmentIn(BaseModel):
    warehouse_code: StrictStr


class ShipmentOut(BaseModel):
    id: str
    order_id: str
    warehouse_code: str
    zone_code: str
    status: str
    items: list[ItemOut]
    weight: WeightOut
    route: list[str]
    cost: MoneyModel
    dispatched_at: datetime
    dispatch_date: date
    promised_date: date
    delivered_at: datetime | None

    @classmethod
    def of(cls, shipment: Shipment) -> ShipmentOut:
        return cls(
            id=shipment.id,
            order_id=shipment.order_id,
            warehouse_code=shipment.warehouse_code,
            zone_code=shipment.zone_code,
            status=shipment.status.value,
            items=[ItemOut(sku=line.sku, quantity=line.quantity) for line in shipment.lines],
            weight=WeightOut.of(shipment.weight),
            route=list(shipment.route),
            cost=MoneyModel.of(shipment.cost),
            dispatched_at=shipment.dispatched_at,
            dispatch_date=shipment.dispatch_date,
            promised_date=shipment.promised_date,
            delivered_at=shipment.delivered_at,
        )


@router.get("/orders/{order_id}/shipping-plan")
def plan_order(order_id: str, service: Service) -> list[ParcelPlanOut]:
    return [ParcelPlanOut.of(plan) for plan in service.plan_order(order_id)]


@router.post("/orders/{order_id}/shipments", status_code=status.HTTP_201_CREATED)
def ship(order_id: str, body: ShipmentIn, service: Service) -> ShipmentOut:
    return ShipmentOut.of(service.ship(order_id, body.warehouse_code))


@router.get("/orders/{order_id}/shipments")
def list_shipments(order_id: str, service: Service) -> list[ShipmentOut]:
    return [ShipmentOut.of(shipment) for shipment in service.shipments_for_order(order_id)]


@router.get("/shipments/{shipment_id}")
def get_shipment(shipment_id: str, service: Service) -> ShipmentOut:
    return ShipmentOut.of(service.get_shipment(shipment_id))


@router.post("/shipments/{shipment_id}/deliver")
def deliver(shipment_id: str, service: Service) -> ShipmentOut:
    return ShipmentOut.of(service.deliver(shipment_id))
