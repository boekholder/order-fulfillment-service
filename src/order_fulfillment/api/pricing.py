from __future__ import annotations

from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Annotated

from fastapi import APIRouter, Depends, Request, status
from pydantic import BaseModel, StrictBool, StrictInt, StrictStr

from order_fulfillment.api.money import MoneyModel
from order_fulfillment.domain.pricing import (
    AppliedDiscount,
    DiscountKind,
    DiscountRule,
    DiscountScope,
    ExchangeRate,
    InvalidExchangeRateError,
    Period,
    PriceList,
    Quote,
    QuoteLine,
)
from order_fulfillment.services.pricing import PricingService

router = APIRouter(tags=["pricing"])


def get_pricing_service(request: Request) -> PricingService:
    service: PricingService = request.app.state.services.pricing
    return service


Service = Annotated[PricingService, Depends(get_pricing_service)]


class PriceListIn(BaseModel):
    code: StrictStr
    name: StrictStr
    currency: StrictStr
    priority: StrictInt
    valid_from: datetime
    valid_until: datetime | None = None


class PriceListOut(BaseModel):
    code: str
    name: str
    currency: str
    priority: int
    valid_from: datetime
    valid_until: datetime | None

    @classmethod
    def of(cls, price_list: PriceList) -> PriceListOut:
        return cls(
            code=price_list.code,
            name=price_list.name,
            currency=price_list.currency,
            priority=price_list.priority,
            valid_from=price_list.period.valid_from,
            valid_until=price_list.period.valid_until,
        )


class PriceIn(BaseModel):
    unit_price: MoneyModel


class PriceOut(BaseModel):
    sku: str
    unit_price: MoneyModel


class ListPriceOut(PriceOut):
    price_list_code: str


class TaxRateIn(BaseModel):
    rate_bp: StrictInt


class TaxRateOut(BaseModel):
    category_code: str
    rate_bp: int


class ExchangeRateIn(BaseModel):
    rate: StrictStr


class ExchangeRateOut(BaseModel):
    source: str
    target: str
    rate: str

    @classmethod
    def of(cls, exchange_rate: ExchangeRate) -> ExchangeRateOut:
        return cls(source=exchange_rate.source, target=exchange_rate.target, rate=str(exchange_rate.rate))


class DiscountModel(BaseModel):
    code: StrictStr
    name: StrictStr
    scope: DiscountScope
    kind: DiscountKind
    target: StrictStr | None = None
    percent_bp: StrictInt | None = None
    amount: MoneyModel | None = None
    priority: StrictInt = 0
    exclusive: StrictBool = False
    min_quantity: StrictInt = 1
    min_subtotal: MoneyModel | None = None
    coupon_code: StrictStr | None = None
    valid_from: datetime
    valid_until: datetime | None = None

    @classmethod
    def of(cls, rule: DiscountRule) -> DiscountModel:
        return cls(
            code=rule.code,
            name=rule.name,
            scope=rule.scope,
            kind=rule.kind,
            target=rule.target,
            percent_bp=rule.percent_bp,
            amount=None if rule.amount is None else MoneyModel.of(rule.amount),
            priority=rule.priority,
            exclusive=rule.exclusive,
            min_quantity=rule.min_quantity,
            min_subtotal=None if rule.min_subtotal is None else MoneyModel.of(rule.min_subtotal),
            coupon_code=rule.coupon_code,
            valid_from=rule.period.valid_from,
            valid_until=rule.period.valid_until,
        )

    def to_rule(self) -> DiscountRule:
        return DiscountRule(
            code=self.code,
            name=self.name,
            scope=self.scope,
            kind=self.kind,
            period=Period(self.valid_from, self.valid_until),
            target=self.target,
            percent_bp=self.percent_bp,
            amount=None if self.amount is None else self.amount.to_money(),
            priority=self.priority,
            exclusive=self.exclusive,
            min_quantity=self.min_quantity,
            min_subtotal=None if self.min_subtotal is None else self.min_subtotal.to_money(),
            coupon_code=self.coupon_code,
        )


class QuoteItemIn(BaseModel):
    sku: StrictStr
    quantity: StrictInt


class QuoteIn(BaseModel):
    currency: StrictStr
    coupon_code: StrictStr | None = None
    items: list[QuoteItemIn]


class AppliedDiscountOut(BaseModel):
    rule_code: str
    amount: MoneyModel

    @classmethod
    def of(cls, discount: AppliedDiscount) -> AppliedDiscountOut:
        return cls(rule_code=discount.rule_code, amount=MoneyModel.of(discount.amount))


class QuoteLineOut(BaseModel):
    sku: str
    quantity: int
    unit_price: MoneyModel
    subtotal: MoneyModel
    discounts: list[AppliedDiscountOut]
    order_discount: MoneyModel
    net: MoneyModel
    tax_rate_bp: int
    tax: MoneyModel
    gross: MoneyModel

    @classmethod
    def of(cls, line: QuoteLine) -> QuoteLineOut:
        return cls(
            sku=line.sku,
            quantity=line.quantity,
            unit_price=MoneyModel.of(line.unit_price),
            subtotal=MoneyModel.of(line.subtotal),
            discounts=[AppliedDiscountOut.of(discount) for discount in line.line_discounts],
            order_discount=MoneyModel.of(line.order_discount),
            net=MoneyModel.of(line.net),
            tax_rate_bp=line.tax_rate_bp,
            tax=MoneyModel.of(line.tax),
            gross=MoneyModel.of(line.gross),
        )


class TotalsOut(BaseModel):
    subtotal: MoneyModel
    discount: MoneyModel
    net: MoneyModel
    tax: MoneyModel
    gross: MoneyModel


class TaxSummaryOut(BaseModel):
    rate_bp: int
    net: MoneyModel
    tax: MoneyModel


class QuoteOut(BaseModel):
    currency: str
    priced_at: datetime
    coupon_code: str | None
    lines: list[QuoteLineOut]
    order_discounts: list[AppliedDiscountOut]
    totals: TotalsOut
    taxes: list[TaxSummaryOut]

    @classmethod
    def of(cls, quote: Quote) -> QuoteOut:
        return cls(
            currency=quote.currency,
            priced_at=quote.priced_at,
            coupon_code=quote.coupon_code,
            lines=[QuoteLineOut.of(line) for line in quote.lines],
            order_discounts=[AppliedDiscountOut.of(discount) for discount in quote.order_discounts],
            totals=TotalsOut(
                subtotal=MoneyModel.of(quote.subtotal),
                discount=MoneyModel.of(quote.discount_total),
                net=MoneyModel.of(quote.net_total),
                tax=MoneyModel.of(quote.tax_total),
                gross=MoneyModel.of(quote.gross_total),
            ),
            taxes=[
                TaxSummaryOut(rate_bp=s.rate_bp, net=MoneyModel.of(s.net), tax=MoneyModel.of(s.tax))
                for s in quote.taxes()
            ],
        )


@router.post("/price-lists", status_code=status.HTTP_201_CREATED)
def create_price_list(body: PriceListIn, service: Service) -> PriceListOut:
    price_list = service.create_price_list(
        body.code, body.name, body.currency, body.priority, body.valid_from, body.valid_until
    )
    return PriceListOut.of(price_list)


@router.get("/price-lists")
def list_price_lists(service: Service) -> list[PriceListOut]:
    return [PriceListOut.of(price_list) for price_list in service.list_price_lists()]


@router.put("/price-lists/{code}/prices/{sku}")
def set_price(code: str, sku: str, body: PriceIn, service: Service) -> ListPriceOut:
    listed = service.set_price(code, sku, body.unit_price.to_money())
    return ListPriceOut(sku=sku, price_list_code=listed.price_list_code, unit_price=MoneyModel.of(listed.unit_price))


@router.get("/prices/{sku}")
def get_price(sku: str, currency: str, service: Service) -> PriceOut:
    return PriceOut(sku=sku, unit_price=MoneyModel.of(service.price_of(sku, currency)))


@router.put("/tax-rates/{category_code}")
def set_tax_rate(category_code: str, body: TaxRateIn, service: Service) -> TaxRateOut:
    tax_rate = service.set_tax_rate(category_code, body.rate_bp)
    return TaxRateOut(category_code=tax_rate.category_code, rate_bp=tax_rate.rate_bp)


@router.get("/tax-rates/{category_code}")
def get_tax_rate(category_code: str, service: Service) -> TaxRateOut:
    return TaxRateOut(category_code=category_code, rate_bp=service.tax_rate_of(category_code))


@router.put("/exchange-rates/{source}/{target}")
def set_exchange_rate(source: str, target: str, body: ExchangeRateIn, service: Service) -> ExchangeRateOut:
    try:
        rate = Decimal(body.rate)
    except InvalidOperation:
        raise InvalidExchangeRateError(f"invalid rate: {body.rate!r}") from None
    return ExchangeRateOut.of(service.set_exchange_rate(source, target, rate))


@router.post("/discounts", status_code=status.HTTP_201_CREATED)
def define_discount(body: DiscountModel, service: Service) -> DiscountModel:
    return DiscountModel.of(service.define_discount(body.to_rule()))


@router.get("/discounts/{code}")
def get_discount(code: str, service: Service) -> DiscountModel:
    return DiscountModel.of(service.get_discount(code))


@router.post("/quotes")
def create_quote(body: QuoteIn, service: Service) -> QuoteOut:
    items = [(item.sku, item.quantity) for item in body.items]
    return QuoteOut.of(service.quote(items, body.currency, body.coupon_code))
