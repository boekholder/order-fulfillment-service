from order_fulfillment.domain.common.errors import ConflictError, NotFoundError


class OutboxEntryNotFoundError(NotFoundError):
    code = "outbox_entry_not_found"

    def __init__(self, entry_id: int) -> None:
        super().__init__(f"outbox entry {entry_id} does not exist")
        self.entry_id = entry_id


class OutboxEntryNotDeadError(ConflictError):
    code = "outbox_entry_not_dead"

    def __init__(self, entry_id: int) -> None:
        super().__init__(f"outbox entry {entry_id} has not failed for good, so it cannot be requeued")
        self.entry_id = entry_id
