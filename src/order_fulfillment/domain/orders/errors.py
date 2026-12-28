from order_fulfillment.domain.common.errors import ConflictError, InvalidInputError, NotFoundError


class InvalidOrderError(InvalidInputError):
    code = "invalid_order"


class InvalidOrderRequestError(InvalidInputError):
    code = "invalid_order_request"


class OrderNotFoundError(NotFoundError):
    code = "order_not_found"

    def __init__(self, order_id: str) -> None:
        super().__init__(f"order {order_id!r} does not exist")
        self.order_id = order_id


class InvalidOrderTransitionError(ConflictError):
    code = "invalid_order_transition"

    def __init__(self, order_id: str, status: str, action: str) -> None:
        super().__init__(f"cannot {action.lower()} order {order_id!r} in status {status}")
        self.order_id = order_id
        self.status = status
        self.action = action


class ConcurrentOrderUpdateError(ConflictError):
    code = "concurrent_order_update"

    def __init__(self, order_id: str) -> None:
        super().__init__(f"order {order_id!r} was changed by someone else; reload and retry")
        self.order_id = order_id


class OrderReservationExpiredError(ConflictError):
    code = "order_reservation_expired"

    def __init__(self, order_id: str, reservation_id: str) -> None:
        super().__init__(f"the stock reserved for order {order_id!r} is no longer held; place the order again")
        self.order_id = order_id
        self.reservation_id = reservation_id


class ShipmentExceedsOrderError(ConflictError):
    code = "shipment_exceeds_order"

    def __init__(self, order_id: str, sku: str, shipped: int, outstanding: int) -> None:
        super().__init__(f"cannot ship {shipped} of {sku!r} for order {order_id!r}: only {outstanding} outstanding")
        self.order_id = order_id
        self.sku = sku
        self.shipped = shipped
        self.outstanding = outstanding
