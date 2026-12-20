from __future__ import annotations

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Request, status
from pydantic import BaseModel, StrictInt, StrictStr

from order_fulfillment.domain.inventory import RequestedItem, Reservation, StockLevel, Warehouse
from order_fulfillment.services.inventory import InventoryService

router = APIRouter(tags=["inventory"])


def get_inventory_service(request: Request) -> InventoryService:
    service: InventoryService = request.app.state.services.inventory
    return service


Service = Annotated[InventoryService, Depends(get_inventory_service)]


class WarehouseIn(BaseModel):
    code: StrictStr
    name: StrictStr
    priority: StrictInt


class WarehouseOut(BaseModel):
    code: str
    name: str
    priority: int

    @classmethod
    def of(cls, warehouse: Warehouse) -> WarehouseOut:
        return cls(code=warehouse.code, name=warehouse.name, priority=warehouse.priority)


class StockReceiptIn(BaseModel):
    sku: StrictStr
    quantity: StrictInt


class StockLevelOut(BaseModel):
    warehouse_code: str
    sku: str
    on_hand: int
    reserved: int
    available: int

    @classmethod
    def of(cls, level: StockLevel) -> StockLevelOut:
        return cls(
            warehouse_code=level.warehouse_code,
            sku=level.sku,
            on_hand=level.on_hand,
            reserved=level.reserved,
            available=level.available,
        )


class SkuStockOut(BaseModel):
    sku: str
    total_available: int
    levels: list[StockLevelOut]


class RequestedItemIn(BaseModel):
    sku: StrictStr
    quantity: StrictInt


class ReservationIn(BaseModel):
    order_ref: StrictStr
    items: list[RequestedItemIn]


class ReservationLineOut(BaseModel):
    sku: str
    warehouse_code: str
    quantity: int


class ReservationOut(BaseModel):
    id: str
    order_ref: str
    status: str
    created_at: datetime
    expires_at: datetime
    lines: list[ReservationLineOut]

    @classmethod
    def of(cls, reservation: Reservation) -> ReservationOut:
        return cls(
            id=reservation.id,
            order_ref=reservation.order_ref,
            status=reservation.status.value,
            created_at=reservation.created_at,
            expires_at=reservation.expires_at,
            lines=[
                ReservationLineOut(sku=line.sku, warehouse_code=line.warehouse_code, quantity=line.quantity)
                for line in reservation.lines
            ],
        )


class ExpiryRunOut(BaseModel):
    expired: list[str]


@router.post("/warehouses", status_code=status.HTTP_201_CREATED)
def add_warehouse(body: WarehouseIn, service: Service) -> WarehouseOut:
    return WarehouseOut.of(service.add_warehouse(body.code, body.name, body.priority))


@router.get("/warehouses")
def list_warehouses(service: Service) -> list[WarehouseOut]:
    return [WarehouseOut.of(warehouse) for warehouse in service.list_warehouses()]


@router.post("/warehouses/{warehouse_code}/stock")
def receive_stock(warehouse_code: str, body: StockReceiptIn, service: Service) -> StockLevelOut:
    return StockLevelOut.of(service.receive_stock(warehouse_code, body.sku, body.quantity))


@router.get("/stock/{sku}")
def get_stock(sku: str, service: Service) -> SkuStockOut:
    levels = service.stock_levels(sku)
    return SkuStockOut(
        sku=sku,
        total_available=sum(level.available for level in levels),
        levels=[StockLevelOut.of(level) for level in levels],
    )


@router.post("/reservations", status_code=status.HTTP_201_CREATED)
def create_reservation(body: ReservationIn, service: Service) -> ReservationOut:
    items = [RequestedItem(item.sku, item.quantity) for item in body.items]
    return ReservationOut.of(service.reserve(body.order_ref, items))


@router.post("/reservations/expire")
def expire_reservations(service: Service) -> ExpiryRunOut:
    return ExpiryRunOut(expired=[reservation.id for reservation in service.expire_due_reservations()])


@router.get("/reservations/{reservation_id}")
def get_reservation(reservation_id: str, service: Service) -> ReservationOut:
    return ReservationOut.of(service.get_reservation(reservation_id))


@router.post("/reservations/{reservation_id}/release")
def release_reservation(reservation_id: str, service: Service) -> ReservationOut:
    return ReservationOut.of(service.release(reservation_id))


@router.post("/reservations/{reservation_id}/fulfill")
def fulfill_reservation(reservation_id: str, service: Service) -> ReservationOut:
    return ReservationOut.of(service.fulfill(reservation_id))
