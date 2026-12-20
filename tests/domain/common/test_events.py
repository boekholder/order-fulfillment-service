from datetime import UTC, datetime

import pytest

from order_fulfillment.domain.common import (
    ConflictError,
    CurrencyMismatchError,
    DomainError,
    DomainEvent,
    InvalidInputError,
    NotFoundError,
)

OCCURRED = datetime(2026, 3, 2, 9, 30, tzinfo=UTC)


def test_domain_event_keeps_all_fields_when_valid() -> None:
    event = DomainEvent("inventory.stock_received", "WH-1/SKU-7", OCCURRED, {"quantity": 12})

    assert event.event_type == "inventory.stock_received"
    assert event.aggregate_id == "WH-1/SKU-7"
    assert event.occurred_at == OCCURRED
    assert event.payload == {"quantity": 12}


@pytest.mark.parametrize(
    ("event_type", "aggregate_id", "occurred_at", "message"),
    [
        ("", "agg", OCCURRED, "event_type"),
        ("type", "", OCCURRED, "aggregate_id"),
        ("type", "agg", datetime(2026, 3, 2, 9, 30), "timezone-aware"),
    ],
)
def test_domain_event_raises_value_error_when_a_field_is_missing_or_naive(
    event_type: str, aggregate_id: str, occurred_at: datetime, message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        DomainEvent(event_type, aggregate_id, occurred_at, {})


@pytest.mark.parametrize(
    ("error_type", "code"),
    [
        (DomainError, "domain_error"),
        (NotFoundError, "not_found"),
        (ConflictError, "conflict"),
        (InvalidInputError, "invalid_input"),
    ],
)
def test_error_categories_expose_stable_codes_and_derive_from_domain_error(
    error_type: type[DomainError], code: str
) -> None:
    assert error_type.code == code
    assert issubclass(error_type, DomainError)


def test_currency_mismatch_error_carries_both_currencies_and_its_code() -> None:
    error = CurrencyMismatchError("EUR", "USD")

    assert error.code == "currency_mismatch"
    assert (error.left, error.right) == ("EUR", "USD")
    assert str(error) == "cannot combine amounts in EUR and USD"
