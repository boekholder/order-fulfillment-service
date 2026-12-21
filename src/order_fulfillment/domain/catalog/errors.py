from collections.abc import Sequence

from order_fulfillment.domain.common.errors import ConflictError, InvalidInputError, NotFoundError


class InvalidCategoryError(InvalidInputError):
    code = "invalid_category"


class InvalidProductError(InvalidInputError):
    code = "invalid_product"


class InvalidVariantError(InvalidInputError):
    code = "invalid_variant"


class InvalidBundleError(InvalidInputError):
    code = "invalid_bundle"


class InvalidItemRequestError(InvalidInputError):
    code = "invalid_item_request"


class UnknownCategoryError(NotFoundError):
    code = "unknown_category"

    def __init__(self, category_code: str) -> None:
        super().__init__(f"category {category_code!r} does not exist")
        self.category_code = category_code


class UnknownProductError(NotFoundError):
    code = "unknown_product"

    def __init__(self, product_code: str) -> None:
        super().__init__(f"product {product_code!r} does not exist")
        self.product_code = product_code


class UnknownItemError(NotFoundError):
    code = "unknown_item"

    def __init__(self, sku: str) -> None:
        super().__init__(f"no variant or bundle with sku {sku!r}")
        self.sku = sku


class DuplicateCategoryError(ConflictError):
    code = "duplicate_category"

    def __init__(self, category_code: str) -> None:
        super().__init__(f"category {category_code!r} already exists")
        self.category_code = category_code


class DuplicateProductError(ConflictError):
    code = "duplicate_product"

    def __init__(self, product_code: str) -> None:
        super().__init__(f"product {product_code!r} already exists")
        self.product_code = product_code


class DuplicateSkuError(ConflictError):
    code = "duplicate_sku"

    def __init__(self, sku: str) -> None:
        super().__init__(f"sku {sku!r} is already used by a variant or bundle")
        self.sku = sku


class DuplicateVariantError(ConflictError):
    code = "duplicate_variant"

    def __init__(self, product_code: str, attributes: Sequence[tuple[str, str]]) -> None:
        described = ", ".join(f"{name}={value}" for name, value in attributes) or "no attributes"
        super().__init__(f"product {product_code!r} already has a variant with {described}")
        self.product_code = product_code
        self.attributes = tuple(attributes)


class BundleCycleError(ConflictError):
    code = "bundle_cycle"

    def __init__(self, path: Sequence[str]) -> None:
        super().__init__(f"bundle would contain itself: {' -> '.join(path)}")
        self.path = list(path)


class BundleTooDeepError(ConflictError):
    code = "bundle_too_deep"

    def __init__(self, sku: str, depth: int, max_depth: int) -> None:
        super().__init__(f"bundle {sku!r} would nest bundles {depth} levels deep, at most {max_depth} are allowed")
        self.sku = sku
        self.depth = depth
        self.max_depth = max_depth


class ItemDiscontinuedError(ConflictError):
    code = "item_discontinued"

    def __init__(self, sku: str) -> None:
        super().__init__(f"item {sku!r} is discontinued")
        self.sku = sku


class ItemNotSellableError(ConflictError):
    code = "item_not_sellable"

    def __init__(self, sku: str, inactive: Sequence[str]) -> None:
        super().__init__(f"item {sku!r} cannot be sold, discontinued: {', '.join(inactive)}")
        self.sku = sku
        self.inactive = list(inactive)
