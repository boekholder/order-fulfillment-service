"""Bundle structure: resolving bundles into variants, nesting depth and cycles.

A component graph maps every bundle SKU to its components. A SKU that is not a key of the graph is a variant.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from order_fulfillment.domain.catalog.errors import BundleCycleError, BundleTooDeepError
from order_fulfillment.domain.catalog.model import BundleComponent

MAX_BUNDLE_DEPTH = 3

type ComponentGraph = Mapping[str, Sequence[BundleComponent]]


def expand(sku: str, quantity: int, graph: ComponentGraph) -> dict[str, int]:
    """Resolves ``quantity`` units of an item into the variants they physically consist of.

    Quantities multiply along each path through nested bundles. A variant that is reached on several paths is counted
    once per path. Returns quantities per variant SKU, sorted by SKU.
    """
    result: dict[str, int] = {}
    _expand_into(sku, quantity, graph, result, ())
    return dict(sorted(result.items()))


def explode(quantities: Mapping[str, int], graph: ComponentGraph) -> dict[str, int]:
    """Resolves several items at once; variants needed by more than one item are added up."""
    total: dict[str, int] = {}
    for sku in sorted(quantities):
        for variant_sku, quantity in expand(sku, quantities[sku], graph).items():
            total[variant_sku] = total.get(variant_sku, 0) + quantity
    return dict(sorted(total.items()))


def reachable(sku: str, graph: ComponentGraph) -> list[str]:
    """The item itself and everything it contains directly or indirectly, sorted by SKU."""
    seen: set[str] = set()
    stack = [sku]
    while stack:
        current = stack.pop()
        if current in seen:
            continue
        seen.add(current)
        stack.extend(component.sku for component in graph.get(current, ()))
    return sorted(seen)


def containing(sku: str, graph: ComponentGraph) -> list[str]:
    """All bundles that contain the item directly or indirectly, sorted by SKU."""
    parents: dict[str, list[str]] = {}
    for bundle_sku, components in graph.items():
        for component in components:
            parents.setdefault(component.sku, []).append(bundle_sku)
    seen: set[str] = set()
    stack = list(parents.get(sku, []))
    while stack:
        current = stack.pop()
        if current in seen:
            continue
        seen.add(current)
        stack.extend(parents.get(current, []))
    return sorted(seen)


def bundle_depth(sku: str, graph: ComponentGraph) -> int:
    """Nesting depth: 0 for a variant, 1 for a bundle of variants, one more for each further level of bundles."""
    return _depth(sku, graph, ())


def check_composition(bundle_sku: str, components: Sequence[BundleComponent], graph: ComponentGraph) -> None:
    """Checks that giving ``bundle_sku`` these components keeps the graph free of cycles and not too deep.

    Raises ``BundleCycleError`` with the path from the bundle back to itself, or ``BundleTooDeepError`` with the
    largest depth among the bundle and all bundles that contain it.
    """
    updated = {**graph, bundle_sku: tuple(components)}
    for component in components:
        path = _path(component.sku, bundle_sku, updated)
        if path is not None:
            raise BundleCycleError([bundle_sku, *path])
    affected = [bundle_sku, *containing(bundle_sku, updated)]
    deepest = max(bundle_depth(sku, updated) for sku in affected)
    if deepest > MAX_BUNDLE_DEPTH:
        raise BundleTooDeepError(bundle_sku, deepest, MAX_BUNDLE_DEPTH)


def inactive_parts(sku: str, graph: ComponentGraph, active: Mapping[str, bool]) -> list[str]:
    """Discontinued items among the item itself and everything it contains, sorted by SKU.

    An item can only be sold if this list is empty.
    """
    return [part for part in reachable(sku, graph) if not active[part]]


def _expand_into(sku: str, quantity: int, graph: ComponentGraph, result: dict[str, int], path: tuple[str, ...]) -> None:
    if sku in path:
        raise BundleCycleError([*path, sku])
    components = graph.get(sku)
    if components is None:
        result[sku] = result.get(sku, 0) + quantity
        return
    for component in components:
        _expand_into(component.sku, quantity * component.quantity, graph, result, (*path, sku))


def _depth(sku: str, graph: ComponentGraph, path: tuple[str, ...]) -> int:
    if sku in path:
        raise BundleCycleError([*path, sku])
    components = graph.get(sku)
    if components is None:
        return 0
    return 1 + max(_depth(component.sku, graph, (*path, sku)) for component in components)


def _path(start: str, target: str, graph: ComponentGraph) -> list[str] | None:
    """A path of containment from ``start`` to ``target``, following components in their stored order."""
    seen: set[str] = set()

    def visit(sku: str) -> list[str] | None:
        if sku == target:
            return [sku]
        if sku in seen:
            return None
        seen.add(sku)
        for component in graph.get(sku, ()):
            rest = visit(component.sku)
            if rest is not None:
                return [sku, *rest]
        return None

    return visit(start)
