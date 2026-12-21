import pytest

from order_fulfillment.domain.common import is_valid_sku


@pytest.mark.parametrize("sku", ["CHAIR-OAK", "A", "9", "9X-2", "SET--A"])
def test_is_valid_sku_accepts_uppercase_letters_digits_and_dashes(sku: str) -> None:
    assert is_valid_sku(sku) is True


@pytest.mark.parametrize("sku", ["", "-CHAIR", "chair", "CHAIR OAK", "CHAIR_OAK", "CHAIR\n", "ÄPFEL"])
def test_is_valid_sku_rejects_empty_lowercase_leading_dash_and_other_characters(sku: str) -> None:
    assert is_valid_sku(sku) is False
