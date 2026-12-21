from order_fulfillment.domain.common.errors import ConflictError, InvalidInputError, NotFoundError


class InvalidPeriodError(InvalidInputError):
    code = "invalid_period"


class InvalidPriceListError(InvalidInputError):
    code = "invalid_price_list"


class InvalidPriceError(InvalidInputError):
    code = "invalid_price"


class InvalidTaxRateError(InvalidInputError):
    code = "invalid_tax_rate"


class InvalidExchangeRateError(InvalidInputError):
    code = "invalid_exchange_rate"


class InvalidDiscountError(InvalidInputError):
    code = "invalid_discount"


class InvalidQuoteRequestError(InvalidInputError):
    code = "invalid_quote_request"


class UnknownPriceListError(NotFoundError):
    code = "unknown_price_list"

    def __init__(self, price_list_code: str) -> None:
        super().__init__(f"price list {price_list_code!r} does not exist")
        self.price_list_code = price_list_code


class UnknownDiscountError(NotFoundError):
    code = "unknown_discount"

    def __init__(self, discount_code: str) -> None:
        super().__init__(f"discount {discount_code!r} does not exist")
        self.discount_code = discount_code


class UnknownCouponError(NotFoundError):
    code = "unknown_coupon"

    def __init__(self, coupon_code: str) -> None:
        super().__init__(f"coupon {coupon_code!r} does not exist")
        self.coupon_code = coupon_code


class DuplicatePriceListError(ConflictError):
    code = "duplicate_price_list"

    def __init__(self, price_list_code: str) -> None:
        super().__init__(f"price list {price_list_code!r} already exists")
        self.price_list_code = price_list_code


class DuplicateDiscountError(ConflictError):
    code = "duplicate_discount"

    def __init__(self, discount_code: str) -> None:
        super().__init__(f"discount {discount_code!r} already exists")
        self.discount_code = discount_code


class DuplicateCouponError(ConflictError):
    code = "duplicate_coupon"

    def __init__(self, coupon_code: str) -> None:
        super().__init__(f"coupon {coupon_code!r} is already used by another discount")
        self.coupon_code = coupon_code


class CouponNotValidError(ConflictError):
    code = "coupon_not_valid"

    def __init__(self, coupon_code: str) -> None:
        super().__init__(f"coupon {coupon_code!r} is not valid at this time")
        self.coupon_code = coupon_code


class MissingPriceError(ConflictError):
    code = "missing_price"

    def __init__(self, sku: str, currency: str) -> None:
        super().__init__(f"no price for {sku!r} in {currency}")
        self.sku = sku
        self.currency = currency


class MissingExchangeRateError(ConflictError):
    code = "missing_exchange_rate"

    def __init__(self, source: str, target: str) -> None:
        super().__init__(f"no exchange rate from {source} to {target}")
        self.source = source
        self.target = target


class MissingTaxRateError(ConflictError):
    code = "missing_tax_rate"

    def __init__(self, category_code: str) -> None:
        super().__init__(f"no tax rate for category {category_code!r} or any of its parents")
        self.category_code = category_code
