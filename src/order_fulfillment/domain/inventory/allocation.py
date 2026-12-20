from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from order_fulfillment.domain.inventory.errors import InsufficientStockError
from order_fulfillment.domain.inventory.model import ReservationLine


@dataclass(frozen=True, slots=True)
class WarehouseStock:
    """Units available per SKU in one warehouse, together with the warehouse's priority."""

    warehouse_code: str
    priority: int
    available: Mapping[str, int]

    def supply(self, sku: str) -> int:
        return max(self.available.get(sku, 0), 0)


def allocate(requested: Mapping[str, int], candidates: Sequence[WarehouseStock]) -> list[ReservationLine]:
    """Distributes the requested quantities over warehouses, using as few warehouses as practical.

    Every shipment from another warehouse is a separate parcel, so the allocation follows a greedy set cover over
    units: it repeatedly picks the warehouse that can supply the most of the still missing units and takes all it can
    from there. Ties go to the lower priority value, then to the lower warehouse code. A request that one warehouse can
    serve completely is therefore always served from a single warehouse.

    Returns lines sorted by SKU and warehouse code. Raises ``InsufficientStockError`` if the combined stock is not
    enough; when several SKUs are short, the alphabetically first one is reported.
    """
    for sku in sorted(requested):
        total = sum(candidate.supply(sku) for candidate in candidates)
        if total < requested[sku]:
            raise InsufficientStockError(sku, requested[sku], total)

    remaining = dict(requested)
    pool = list(candidates)
    lines: list[ReservationLine] = []
    while any(quantity > 0 for quantity in remaining.values()):
        best = min(pool, key=lambda c: (-_coverage(c, remaining), c.priority, c.warehouse_code))
        pool.remove(best)
        for sku in sorted(remaining):
            taken = min(remaining[sku], best.supply(sku))
            if taken > 0:
                lines.append(ReservationLine(sku, best.warehouse_code, taken))
                remaining[sku] -= taken
    return sorted(lines, key=lambda line: (line.sku, line.warehouse_code))


def _coverage(candidate: WarehouseStock, remaining: Mapping[str, int]) -> int:
    return sum(min(quantity, candidate.supply(sku)) for sku, quantity in remaining.items())
