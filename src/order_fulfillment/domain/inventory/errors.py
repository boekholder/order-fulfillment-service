from order_fulfillment.domain.common.errors import ConflictError, InvalidInputError, NotFoundError


class InvalidWarehouseError(InvalidInputError):
    code = "invalid_warehouse"


class InvalidSkuError(InvalidInputError):
    code = "invalid_sku"


class InvalidQuantityError(InvalidInputError):
    code = "invalid_quantity"


class InvalidReservationRequestError(InvalidInputError):
    code = "invalid_reservation_request"


class UnknownWarehouseError(NotFoundError):
    code = "unknown_warehouse"

    def __init__(self, warehouse_code: str) -> None:
        super().__init__(f"warehouse {warehouse_code!r} does not exist")
        self.warehouse_code = warehouse_code


class DuplicateWarehouseError(ConflictError):
    code = "duplicate_warehouse"

    def __init__(self, warehouse_code: str) -> None:
        super().__init__(f"warehouse {warehouse_code!r} already exists")
        self.warehouse_code = warehouse_code


class InsufficientStockError(ConflictError):
    code = "insufficient_stock"

    def __init__(self, sku: str, requested: int, available: int) -> None:
        super().__init__(f"requested {requested} of {sku!r}, but only {available} available")
        self.sku = sku
        self.requested = requested
        self.available = available


class ReservationNotFoundError(NotFoundError):
    code = "reservation_not_found"

    def __init__(self, reservation_id: str) -> None:
        super().__init__(f"reservation {reservation_id!r} does not exist")
        self.reservation_id = reservation_id


class DuplicateReservationError(ConflictError):
    code = "duplicate_reservation"

    def __init__(self, order_ref: str) -> None:
        super().__init__(f"order {order_ref!r} already has a reservation holding stock")
        self.order_ref = order_ref


class InvalidReservationStateError(ConflictError):
    code = "invalid_reservation_state"

    def __init__(self, reservation_id: str, status: str, action: str) -> None:
        super().__init__(f"cannot {action} reservation {reservation_id!r} in status {status}")
        self.reservation_id = reservation_id
        self.status = status
        self.action = action


class ReservationExpiredError(ConflictError):
    code = "reservation_expired"

    def __init__(self, reservation_id: str) -> None:
        super().__init__(f"reservation {reservation_id!r} has expired")
        self.reservation_id = reservation_id


class NothingToFulfillError(ConflictError):
    code = "nothing_to_fulfill"

    def __init__(self, reservation_id: str, warehouse_code: str) -> None:
        super().__init__(f"reservation {reservation_id!r} holds no open units in warehouse {warehouse_code!r}")
        self.reservation_id = reservation_id
        self.warehouse_code = warehouse_code
