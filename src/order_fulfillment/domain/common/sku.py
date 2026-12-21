import re

_SKU = re.compile(r"[A-Z0-9][A-Z0-9-]*")


def is_valid_sku(value: str) -> bool:
    """A SKU consists of uppercase letters, digits and dashes and does not start with a dash."""
    return _SKU.fullmatch(value) is not None
