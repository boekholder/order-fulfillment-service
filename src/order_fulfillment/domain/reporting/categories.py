from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from order_fulfillment.domain.catalog.model import Category
from order_fulfillment.domain.common.money import Money
from order_fulfillment.domain.reporting.window import ReportWindow


@dataclass(frozen=True, slots=True)
class CategoryFigures:
    """Units and money of sold items in a category.

    ``sales`` is what the customers paid for the items, tax included; ``refunds`` is what was given back for items of
    the category in the window, whenever they were paid.
    """

    units: int
    sales: Money
    refunds: Money

    @classmethod
    def zero(cls, currency: str) -> CategoryFigures:
        return cls(0, Money.zero(currency), Money.zero(currency))

    @property
    def revenue(self) -> Money:
        return self.sales - self.refunds

    @property
    def is_empty(self) -> bool:
        return self.units == 0 and self.sales.is_zero() and self.refunds.is_zero()

    def __add__(self, other: CategoryFigures) -> CategoryFigures:
        return CategoryFigures(self.units + other.units, self.sales + other.sales, self.refunds + other.refunds)


@dataclass(frozen=True, slots=True)
class CategoryRow:
    """A category of the tree with the figures of its own items and of all categories below it.

    ``depth`` is 0 for root categories and grows by one per level.
    """

    category: Category
    depth: int
    figures: CategoryFigures


@dataclass(frozen=True, slots=True)
class CategoryReport:
    """Sales per category in one currency; ``total`` covers every sold item exactly once."""

    window: ReportWindow
    currency: str
    rows: tuple[CategoryRow, ...]
    total: CategoryFigures


def build_category_report(
    window: ReportWindow,
    currency: str,
    categories: Sequence[Category],
    own: Mapping[str, CategoryFigures],
) -> CategoryReport:
    """Rolls the figures of each category's own items up the category tree.

    ``own`` gives, per category code, the figures of the items filed directly under that category. The rows follow
    the tree depth first, children ordered by code, and leave out every category without any sales or refunds in
    itself or below it.
    """
    children: dict[str | None, list[Category]] = {}
    for category in sorted(categories, key=lambda c: c.code):
        children.setdefault(category.parent_code, []).append(category)
    zero = CategoryFigures.zero(currency)

    def visit(category: Category, depth: int) -> tuple[CategoryFigures, list[CategoryRow]]:
        figures = own.get(category.code, zero)
        below: list[CategoryRow] = []
        for child in children.get(category.code, []):
            child_figures, child_rows = visit(child, depth + 1)
            figures = figures + child_figures
            below.extend(child_rows)
        if figures.is_empty:
            return figures, []
        return figures, [CategoryRow(category, depth, figures), *below]

    total = zero
    rows: list[CategoryRow] = []
    for root in children.get(None, []):
        root_figures, root_rows = visit(root, 0)
        total = total + root_figures
        rows.extend(root_rows)
    return CategoryReport(window, currency, tuple(rows), total)
