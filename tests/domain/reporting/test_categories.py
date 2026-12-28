from datetime import date

from hypothesis import given
from hypothesis import strategies as st

from order_fulfillment.domain.catalog import Category
from order_fulfillment.domain.common import Money
from order_fulfillment.domain.reporting import CategoryFigures, CategoryRow, ReportWindow, build_category_report

WINDOW = ReportWindow(date(2026, 3, 1), date(2026, 3, 31), "Europe/Berlin")

HOME = Category("HOME", "Home")
FURNITURE = Category("FURNITURE", "Furniture", "HOME")
CHAIRS = Category("CHAIRS", "Chairs", "FURNITURE")
TABLES = Category("TABLES", "Tables", "FURNITURE")
LIGHT = Category("LIGHT", "Lighting", "HOME")
GARDEN = Category("GARDEN", "Garden")
PLANTS = Category("PLANTS", "Plants", "GARDEN")
TREE = [LIGHT, PLANTS, HOME, TABLES, CHAIRS, GARDEN, FURNITURE]


def eur(cents: int) -> Money:
    return Money(cents, "EUR")


def figures(units: int, sales: int, refunds: int) -> CategoryFigures:
    return CategoryFigures(units, eur(sales), eur(refunds))


OWN = {
    "CHAIRS": figures(5, 26400, 1200),
    "FURNITURE": figures(2, 9910, 0),
    "LIGHT": figures(3, 4141, 4141),
    "PLANTS": figures(0, 0, 333),
}


class TestCategoryFigures:
    def test_revenue_is_sales_minus_refunds(self) -> None:
        assert figures(5, 26400, 1200).revenue == eur(25200)

    def test_figures_add_up_field_by_field(self) -> None:
        assert figures(5, 26400, 1200) + figures(2, 9910, 333) == figures(7, 36310, 1533)

    def test_figures_are_empty_only_without_units_sales_and_refunds(self) -> None:
        assert CategoryFigures.zero("EUR").is_empty
        assert not figures(0, 0, 333).is_empty
        assert not figures(0, 1, 0).is_empty
        assert not figures(1, 0, 0).is_empty


class TestBuildCategoryReport:
    def test_report_rolls_figures_up_the_tree_depth_first_and_skips_categories_without_activity(self) -> None:
        report = build_category_report(WINDOW, "EUR", TREE, OWN)

        assert report.rows == (
            CategoryRow(GARDEN, 0, figures(0, 0, 333)),
            CategoryRow(PLANTS, 1, figures(0, 0, 333)),
            CategoryRow(HOME, 0, figures(10, 40451, 5341)),
            CategoryRow(FURNITURE, 1, figures(7, 36310, 1200)),
            CategoryRow(CHAIRS, 2, figures(5, 26400, 1200)),
            CategoryRow(LIGHT, 1, figures(3, 4141, 4141)),
        )
        assert report.total == figures(10, 40451, 5674)
        assert (report.window, report.currency) == (WINDOW, "EUR")

    def test_report_lists_a_category_whose_items_were_fully_refunded(self) -> None:
        report = build_category_report(WINDOW, "EUR", TREE, {"LIGHT": figures(3, 4141, 4141)})

        assert [(row.category.code, row.figures.revenue) for row in report.rows] == [
            ("HOME", eur(0)),
            ("LIGHT", eur(0)),
        ]

    def test_report_is_empty_when_nothing_was_sold_or_refunded(self) -> None:
        report = build_category_report(WINDOW, "USD", TREE, {})

        assert report.rows == ()
        assert report.total == CategoryFigures.zero("USD")


@st.composite
def trees(draw: st.DrawFn) -> tuple[list[Category], dict[str, CategoryFigures]]:
    size = draw(st.integers(1, 12))
    categories: list[Category] = []
    for index in range(size):
        parent = draw(st.one_of(st.none(), st.integers(0, index - 1))) if index else None
        categories.append(Category(f"C{index:02d}", f"Category {index}", None if parent is None else f"C{parent:02d}"))
    own = draw(
        st.dictionaries(
            st.sampled_from([c.code for c in categories]),
            st.builds(figures, st.integers(0, 50), st.integers(0, 90_000), st.integers(0, 9_000)),
        )
    )
    return categories, own


class TestCategoryRollupProperties:
    @given(trees())
    def test_total_adds_up_the_own_figures_of_every_category(
        self, tree: tuple[list[Category], dict[str, CategoryFigures]]
    ) -> None:
        categories, own = tree

        report = build_category_report(WINDOW, "EUR", categories, own)

        assert report.total.units == sum(f.units for f in own.values())
        assert report.total.sales == eur(sum(f.sales.cents for f in own.values()))
        assert report.total.refunds == eur(sum(f.refunds.cents for f in own.values()))

    @given(trees())
    def test_every_row_holds_its_own_figures_plus_those_of_all_categories_below_it(
        self, tree: tuple[list[Category], dict[str, CategoryFigures]]
    ) -> None:
        categories, own = tree
        parents = {c.code: c.parent_code for c in categories}

        def below_or_self(code: str, ancestor: str) -> bool:
            current: str | None = code
            while current is not None:
                if current == ancestor:
                    return True
                current = parents[current]
            return False

        report = build_category_report(WINDOW, "EUR", categories, own)

        listed = {row.category.code for row in report.rows}
        for category in categories:
            subtree = [f for code, f in own.items() if below_or_self(code, category.code)]
            expected = sum(subtree, CategoryFigures.zero("EUR"))
            assert (category.code in listed) == (not expected.is_empty)
        for row in report.rows:
            subtree = [f for code, f in own.items() if below_or_self(code, row.category.code)]
            assert row.figures == sum(subtree, CategoryFigures.zero("EUR"))
            depth = 0
            parent = row.category.parent_code
            while parent is not None:
                depth += 1
                parent = parents[parent]
            assert row.depth == depth
