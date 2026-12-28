from order_fulfillment.domain.common.errors import ConflictError, InvalidInputError, NotFoundError


class InvalidShippingSetupError(InvalidInputError):
    code = "invalid_shipping_setup"


class UnknownHubError(NotFoundError):
    code = "unknown_hub"

    def __init__(self, hub_code: str) -> None:
        super().__init__(f"hub {hub_code!r} does not exist")
        self.hub_code = hub_code


class DuplicateHubError(ConflictError):
    code = "duplicate_hub"

    def __init__(self, hub_code: str) -> None:
        super().__init__(f"hub {hub_code!r} already exists")
        self.hub_code = hub_code


class UnknownZoneError(NotFoundError):
    code = "unknown_zone"

    def __init__(self, zone_code: str) -> None:
        super().__init__(f"delivery zone {zone_code!r} does not exist")
        self.zone_code = zone_code


class DuplicateZoneError(ConflictError):
    code = "duplicate_zone"

    def __init__(self, zone_code: str) -> None:
        super().__init__(f"delivery zone {zone_code!r} already exists")
        self.zone_code = zone_code


class DuplicateHolidayError(ConflictError):
    code = "duplicate_holiday"

    def __init__(self, day: str) -> None:
        super().__init__(f"{day} is already a holiday")
        self.day = day


class NoRouteError(ConflictError):
    code = "no_route"

    def __init__(self, origin: str, destination: str) -> None:
        super().__init__(f"no lanes lead from hub {origin!r} to hub {destination!r}")
        self.origin = origin
        self.destination = destination


class TariffNotConfiguredError(ConflictError):
    code = "tariff_not_configured"

    def __init__(self) -> None:
        super().__init__("no parcel tariff has been set up")


class ParcelTooHeavyError(ConflictError):
    code = "parcel_too_heavy"

    def __init__(self, chargeable_grams: int, max_grams: int) -> None:
        super().__init__(f"a parcel of {chargeable_grams} g exceeds the heaviest tariff bracket of {max_grams} g")
        self.chargeable_grams = chargeable_grams
        self.max_grams = max_grams


class WarehouseNotConnectedError(ConflictError):
    code = "warehouse_not_connected"

    def __init__(self, warehouse_code: str) -> None:
        super().__init__(f"warehouse {warehouse_code!r} is not connected to a hub")
        self.warehouse_code = warehouse_code


class NothingToShipError(ConflictError):
    code = "nothing_to_ship"

    def __init__(self, order_id: str, warehouse_code: str) -> None:
        super().__init__(f"order {order_id!r} has nothing left to ship from warehouse {warehouse_code!r}")
        self.order_id = order_id
        self.warehouse_code = warehouse_code


class ShipmentNotFoundError(NotFoundError):
    code = "shipment_not_found"

    def __init__(self, shipment_id: str) -> None:
        super().__init__(f"shipment {shipment_id!r} does not exist")
        self.shipment_id = shipment_id


class InvalidShipmentStateError(ConflictError):
    code = "invalid_shipment_state"

    def __init__(self, shipment_id: str, status: str, action: str) -> None:
        super().__init__(f"cannot {action} shipment {shipment_id!r} in status {status}")
        self.shipment_id = shipment_id
        self.status = status
        self.action = action
