from __future__ import annotations

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Request, status
from pydantic import BaseModel, StrictInt, StrictStr

from order_fulfillment.api.money import MoneyModel
from order_fulfillment.domain.orders import InvalidOrderRequestError, Order, OrderLine, OrderStatus
from order_fulfillment.services.orders import OrderService

router = APIRouter(tags=["orders"])


def get_order_service(request: Request) -> OrderService:
    service: OrderService = request.app.state.services.orders
    return service


Service = Annotated[OrderService, Depends(get_order_service)]


class OrderItemIn(BaseModel):
    sku: StrictStr
    quantity: StrictInt


class OrderIn(BaseModel):
    items: list[OrderItemIn]
    currency: StrictStr
    destination: StrictStr
    coupon_code: StrictStr | None = None


class LinePartOut(BaseModel):
    sku: str
    quantity: int
    shipped: int


class OrderLineOut(BaseModel):
    line_no: int
    sku: str
    quantity: int
    unit_price: MoneyModel
    subtotal: MoneyModel
    discount: MoneyModel
    net: MoneyModel
    tax_rate_bp: int
    tax: MoneyModel
    gross: MoneyModel
    parts: list[LinePartOut]

    @classmethod
    def of(cls, line: OrderLine) -> OrderLineOut:
        return cls(
            line_no=line.line_no,
            sku=line.sku,
            quantity=line.quantity,
            unit_price=MoneyModel.of(line.unit_price),
            subtotal=MoneyModel.of(line.subtotal),
            discount=MoneyModel.of(line.discount),
            net=MoneyModel.of(line.net),
            tax_rate_bp=line.tax_rate_bp,
            tax=MoneyModel.of(line.tax),
            gross=MoneyModel.of(line.gross),
            parts=[LinePartOut(sku=part.sku, quantity=part.quantity, shipped=part.shipped) for part in line.parts],
        )


class OrderTotalsOut(BaseModel):
    subtotal: MoneyModel
    discount: MoneyModel
    net: MoneyModel
    tax: MoneyModel
    gross: MoneyModel


class OrderOut(BaseModel):
    id: str
    status: str
    currency: str
    coupon_code: str | None
    reservation_id: str
    destination: str
    placed_at: datetime
    updated_at: datetime
    cancellation_reason: str | None
    allowed_actions: list[str]
    lines: list[OrderLineOut]
    totals: OrderTotalsOut

    @classmethod
    def of(cls, order: Order) -> OrderOut:
        return cls(
            id=order.id,
            status=order.status.value,
            currency=order.currency,
            coupon_code=order.coupon_code,
            reservation_id=order.reservation_id,
            destination=order.destination,
            placed_at=order.placed_at,
            updated_at=order.updated_at,
            cancellation_reason=None if order.cancellation_reason is None else order.cancellation_reason.value,
            allowed_actions=[action.value for action in order.allowed_actions()],
            lines=[OrderLineOut.of(line) for line in order.lines],
            totals=OrderTotalsOut(
                subtotal=MoneyModel.of(order.subtotal),
                discount=MoneyModel.of(order.discount_total),
                net=MoneyModel.of(order.net_total),
                tax=MoneyModel.of(order.tax_total),
                gross=MoneyModel.of(order.gross_total),
            ),
        )


@router.post("/orders", status_code=status.HTTP_201_CREATED)
def place_order(body: OrderIn, service: Service) -> OrderOut:
    items = [(item.sku, item.quantity) for item in body.items]
    return OrderOut.of(service.place_order(items, body.currency, body.destination, body.coupon_code))


@router.get("/orders")
def list_orders(service: Service, status: str | None = None) -> list[OrderOut]:
    if status is not None and status not in OrderStatus:
        raise InvalidOrderRequestError(f"unknown order status: {status!r}")
    wanted = None if status is None else OrderStatus(status)
    return [OrderOut.of(order) for order in service.list_orders(wanted)]


@router.get("/orders/{order_id}")
def get_order(order_id: str, service: Service) -> OrderOut:
    return OrderOut.of(service.get_order(order_id))


@router.post("/orders/{order_id}/cancel")
def cancel_order(order_id: str, service: Service) -> OrderOut:
    return OrderOut.of(service.cancel_order(order_id))
