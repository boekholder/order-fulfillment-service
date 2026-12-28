from __future__ import annotations

from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel

from order_fulfillment.api.money import MoneyModel
from order_fulfillment.domain.common import Money
from order_fulfillment.domain.reporting import (
    CategoryFigures,
    CategoryRow,
    CouponSales,
    Granularity,
    InvalidReportRequestError,
    ReportWindow,
    SalesFigures,
    SalesPeriod,
)
from order_fulfillment.services.reporting import ReportingService

router = APIRouter(prefix="/reports", tags=["reporting"])


def get_reporting_service(request: Request) -> ReportingService:
    service: ReportingService = request.app.state.services.reporting
    return service


Service = Annotated[ReportingService, Depends(get_reporting_service)]
FirstDay = Annotated[date, Query(alias="from")]
LastDay = Annotated[date, Query(alias="to")]


def _money(amount: Money | None) -> MoneyModel | None:
    return None if amount is None else MoneyModel.of(amount)


class WindowOut(BaseModel):
    first_day: date
    last_day: date
    time_zone: str
    currency: str

    @classmethod
    def of(cls, window: ReportWindow, currency: str) -> WindowOut:
        return cls(first_day=window.first_day, last_day=window.last_day, time_zone=window.time_zone, currency=currency)


class SalesFiguresOut(BaseModel):
    orders: int
    sales: MoneyModel
    refunds: MoneyModel
    revenue: MoneyModel
    average_order_value: MoneyModel | None

    @classmethod
    def of(cls, figures: SalesFigures) -> SalesFiguresOut:
        return cls(
            orders=figures.orders,
            sales=MoneyModel.of(figures.sales),
            refunds=MoneyModel.of(figures.refunds),
            revenue=MoneyModel.of(figures.revenue),
            average_order_value=_money(figures.average_order_value),
        )


class SalesPeriodOut(SalesFiguresOut):
    first_day: date
    last_day: date

    @classmethod
    def of_period(cls, period: SalesPeriod) -> SalesPeriodOut:
        figures = SalesFiguresOut.of(period.figures)
        return cls(first_day=period.bucket.first_day, last_day=period.bucket.last_day, **figures.model_dump())


class SalesReportOut(BaseModel):
    window: WindowOut
    granularity: str
    periods: list[SalesPeriodOut]
    total: SalesFiguresOut


class CategoryFiguresOut(BaseModel):
    units: int
    sales: MoneyModel
    refunds: MoneyModel
    revenue: MoneyModel

    @classmethod
    def of(cls, figures: CategoryFigures) -> CategoryFiguresOut:
        return cls(
            units=figures.units,
            sales=MoneyModel.of(figures.sales),
            refunds=MoneyModel.of(figures.refunds),
            revenue=MoneyModel.of(figures.revenue),
        )


class CategoryRowOut(CategoryFiguresOut):
    code: str
    name: str
    parent_code: str | None
    depth: int

    @classmethod
    def of_row(cls, row: CategoryRow) -> CategoryRowOut:
        figures = CategoryFiguresOut.of(row.figures)
        return cls(
            code=row.category.code,
            name=row.category.name,
            parent_code=row.category.parent_code,
            depth=row.depth,
            **figures.model_dump(),
        )


class CategoryReportOut(BaseModel):
    window: WindowOut
    categories: list[CategoryRowOut]
    total: CategoryFiguresOut


class CouponOut(BaseModel):
    coupon_code: str | None
    orders: int
    sales: MoneyModel
    discount: MoneyModel
    average_order_value: MoneyModel | None

    @classmethod
    def of(cls, coupon: CouponSales) -> CouponOut:
        return cls(
            coupon_code=coupon.coupon_code,
            orders=coupon.orders,
            sales=MoneyModel.of(coupon.sales),
            discount=MoneyModel.of(coupon.discount),
            average_order_value=_money(coupon.average_order_value),
        )


class CouponReportOut(BaseModel):
    window: WindowOut
    coupons: list[CouponOut]


class KpisOut(BaseModel):
    window: WindowOut
    orders_placed: int
    orders_cancelled: int
    cancellation_rate_bp: int | None
    orders_paid: int
    sales: MoneyModel
    average_order_value: MoneyModel | None
    shipments_dispatched: int
    shipments_delivered: int
    shipments_on_time: int
    on_time_rate_bp: int | None


@router.get("/sales")
def sales_report(
    service: Service,
    first_day: FirstDay,
    last_day: LastDay,
    time_zone: str = "UTC",
    granularity: str = Granularity.DAY.value,
    currency: str | None = None,
) -> SalesReportOut:
    if granularity not in Granularity:
        raise InvalidReportRequestError(f"unknown granularity: {granularity!r}")
    report = service.sales_report(first_day, last_day, time_zone, Granularity(granularity), currency)
    return SalesReportOut(
        window=WindowOut.of(report.window, report.currency),
        granularity=report.granularity.value,
        periods=[SalesPeriodOut.of_period(period) for period in report.periods],
        total=SalesFiguresOut.of(report.total),
    )


@router.get("/sales-by-category")
def category_report(
    service: Service, first_day: FirstDay, last_day: LastDay, time_zone: str = "UTC", currency: str | None = None
) -> CategoryReportOut:
    report = service.category_report(first_day, last_day, time_zone, currency)
    return CategoryReportOut(
        window=WindowOut.of(report.window, report.currency),
        categories=[CategoryRowOut.of_row(row) for row in report.rows],
        total=CategoryFiguresOut.of(report.total),
    )


@router.get("/coupons")
def coupon_report(
    service: Service, first_day: FirstDay, last_day: LastDay, time_zone: str = "UTC", currency: str | None = None
) -> CouponReportOut:
    report = service.coupon_report(first_day, last_day, time_zone, currency)
    return CouponReportOut(
        window=WindowOut.of(report.window, report.currency), coupons=[CouponOut.of(c) for c in report.coupons]
    )


@router.get("/kpis")
def kpis(
    service: Service, first_day: FirstDay, last_day: LastDay, time_zone: str = "UTC", currency: str | None = None
) -> KpisOut:
    figures = service.kpis(first_day, last_day, time_zone, currency)
    return KpisOut(
        window=WindowOut.of(figures.window, figures.currency),
        orders_placed=figures.orders_placed,
        orders_cancelled=figures.orders_cancelled,
        cancellation_rate_bp=figures.cancellation_rate_bp,
        orders_paid=figures.orders_paid,
        sales=MoneyModel.of(figures.sales),
        average_order_value=_money(figures.average_order_value),
        shipments_dispatched=figures.shipments_dispatched,
        shipments_delivered=figures.shipments_delivered,
        shipments_on_time=figures.shipments_on_time,
        on_time_rate_bp=figures.on_time_rate_bp,
    )
