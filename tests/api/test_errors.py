import pytest

from order_fulfillment.api.errors import status_for
from order_fulfillment.domain.common import (
    ConflictError,
    CurrencyMismatchError,
    DomainError,
    InvalidInputError,
    NotFoundError,
)
from order_fulfillment.domain.inventory import InsufficientStockError, ReservationNotFoundError


@pytest.mark.parametrize(
    ("error", "status"),
    [
        (NotFoundError("x"), 404),
        (ReservationNotFoundError("res-1"), 404),
        (ConflictError("x"), 409),
        (InsufficientStockError("CHAIR", 5, 2), 409),
        (InvalidInputError("x"), 422),
        (CurrencyMismatchError("EUR", "USD"), 422),
        (DomainError("x"), 422),
    ],
)
def test_status_for_maps_error_category_to_http_status(error: DomainError, status: int) -> None:
    assert status_for(error) == status
