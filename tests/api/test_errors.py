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
from order_fulfillment.domain.payments import PaymentDeclinedError, RefundExceedsRefundableError


@pytest.mark.parametrize(
    ("error", "status"),
    [
        (NotFoundError("x"), 404),
        (ReservationNotFoundError("res-1"), 404),
        (ConflictError("x"), 409),
        (InsufficientStockError("CHAIR", 5, 2), 409),
        (RefundExceedsRefundableError("pay-1", 500, 400), 409),
        (PaymentDeclinedError("pay-1", "ord-1", "card_declined"), 402),
        (InvalidInputError("x"), 422),
        (CurrencyMismatchError("EUR", "USD"), 422),
        (DomainError("x"), 422),
    ],
)
def test_status_for_maps_error_category_to_http_status(error: DomainError, status: int) -> None:
    assert status_for(error) == status
