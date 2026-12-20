class DomainError(Exception):
    """Base class for violations of business rules.

    ``code`` is a stable, machine-readable identifier of the rule that was violated.
    """

    code = "domain_error"


class NotFoundError(DomainError):
    """A referenced entity does not exist."""

    code = "not_found"


class ConflictError(DomainError):
    """The request is valid but conflicts with the current state."""

    code = "conflict"


class InvalidInputError(DomainError):
    """The request itself is malformed or violates a value constraint."""

    code = "invalid_input"


class CurrencyMismatchError(DomainError):
    code = "currency_mismatch"

    def __init__(self, left: str, right: str) -> None:
        super().__init__(f"cannot combine amounts in {left} and {right}")
        self.left = left
        self.right = right
