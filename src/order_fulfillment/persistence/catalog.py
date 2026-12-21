from __future__ import annotations

import sqlite3
from collections.abc import Collection

from order_fulfillment.domain.catalog import Bundle, BundleComponent, Category, Dimensions, Product, Variant


class CategoryRepository:
    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection

    def add(self, category: Category) -> None:
        self._connection.execute(
            "INSERT INTO categories (code, name, parent_code) VALUES (?, ?, ?)",
            (category.code, category.name, category.parent_code),
        )

    def get(self, code: str) -> Category | None:
        row = self._connection.execute(
            "SELECT code, name, parent_code FROM categories WHERE code = ?", (code,)
        ).fetchone()
        return None if row is None else _to_category(row)

    def list_all(self) -> list[Category]:
        rows = self._connection.execute("SELECT code, name, parent_code FROM categories ORDER BY code")
        return [_to_category(row) for row in rows]

    def lineage(self, code: str) -> list[Category]:
        """The category and all its ancestors, from the root down to the category itself; empty if unknown."""
        rows = self._connection.execute(
            "WITH RECURSIVE lineage (code, name, parent_code, depth) AS ("
            "  SELECT code, name, parent_code, 0 FROM categories WHERE code = ?"
            "  UNION ALL"
            "  SELECT c.code, c.name, c.parent_code, l.depth + 1"
            "  FROM categories c JOIN lineage l ON c.code = l.parent_code"
            ") "
            "SELECT code, name, parent_code FROM lineage ORDER BY depth DESC",
            (code,),
        )
        return [_to_category(row) for row in rows]


class ProductRepository:
    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection

    def add(self, product: Product) -> None:
        self._connection.execute(
            "INSERT INTO products (code, name, category_code) VALUES (?, ?, ?)",
            (product.code, product.name, product.category_code),
        )
        self._connection.executemany(
            "INSERT INTO product_attributes (product_code, position, name) VALUES (?, ?, ?)",
            [(product.code, position, name) for position, name in enumerate(product.attribute_names, start=1)],
        )

    def get(self, code: str) -> Product | None:
        row = self._connection.execute(
            "SELECT code, name, category_code FROM products WHERE code = ?", (code,)
        ).fetchone()
        if row is None:
            return None
        names = self._connection.execute(
            "SELECT name FROM product_attributes WHERE product_code = ? ORDER BY position", (code,)
        )
        return Product(row["code"], row["name"], row["category_code"], tuple(name["name"] for name in names))


class VariantRepository:
    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection

    def add(self, variant: Variant) -> None:
        dimensions = variant.dimensions
        self._connection.execute(
            "INSERT INTO variants (sku, product_code, weight_grams, length_mm, width_mm, height_mm, active) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                variant.sku,
                variant.product_code,
                variant.weight_grams,
                dimensions.length_mm,
                dimensions.width_mm,
                dimensions.height_mm,
                int(variant.active),
            ),
        )
        self._connection.executemany(
            "INSERT INTO variant_attributes (sku, position, name, value) VALUES (?, ?, ?, ?)",
            [
                (variant.sku, position, name, value)
                for position, (name, value) in enumerate(variant.attributes, start=1)
            ],
        )

    def get(self, sku: str) -> Variant | None:
        row = self._connection.execute(
            "SELECT sku, product_code, weight_grams, length_mm, width_mm, height_mm, active "
            "FROM variants WHERE sku = ?",
            (sku,),
        ).fetchone()
        return None if row is None else self._to_variant(row)

    def for_product(self, product_code: str) -> list[Variant]:
        rows = self._connection.execute(
            "SELECT sku, product_code, weight_grams, length_mm, width_mm, height_mm, active "
            "FROM variants WHERE product_code = ? ORDER BY sku",
            (product_code,),
        ).fetchall()
        return [self._to_variant(row) for row in rows]

    def category_of(self, sku: str) -> str | None:
        row = self._connection.execute(
            "SELECT p.category_code FROM variants v JOIN products p ON p.code = v.product_code WHERE v.sku = ?",
            (sku,),
        ).fetchone()
        return None if row is None else str(row["category_code"])

    def update_active(self, variant: Variant) -> None:
        self._connection.execute("UPDATE variants SET active = ? WHERE sku = ?", (int(variant.active), variant.sku))

    def _to_variant(self, row: sqlite3.Row) -> Variant:
        attributes = self._connection.execute(
            "SELECT name, value FROM variant_attributes WHERE sku = ? ORDER BY position", (row["sku"],)
        )
        return Variant(
            sku=row["sku"],
            product_code=row["product_code"],
            attributes=tuple((attribute["name"], attribute["value"]) for attribute in attributes),
            weight_grams=row["weight_grams"],
            dimensions=Dimensions(row["length_mm"], row["width_mm"], row["height_mm"]),
            active=bool(row["active"]),
        )


class BundleRepository:
    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection

    def add(self, bundle: Bundle) -> None:
        self._connection.execute(
            "INSERT INTO bundles (sku, name, category_code, active) VALUES (?, ?, ?, ?)",
            (bundle.sku, bundle.name, bundle.category_code, int(bundle.active)),
        )
        self._insert_components(bundle)

    def get(self, sku: str) -> Bundle | None:
        row = self._connection.execute(
            "SELECT sku, name, category_code, active FROM bundles WHERE sku = ?", (sku,)
        ).fetchone()
        if row is None:
            return None
        components = self._connection.execute(
            "SELECT component_sku, quantity FROM bundle_components WHERE bundle_sku = ? ORDER BY line_no", (sku,)
        )
        return Bundle(
            sku=row["sku"],
            name=row["name"],
            category_code=row["category_code"],
            components=tuple(BundleComponent(c["component_sku"], c["quantity"]) for c in components),
            active=bool(row["active"]),
        )

    def replace_components(self, bundle: Bundle) -> None:
        self._connection.execute("DELETE FROM bundle_components WHERE bundle_sku = ?", (bundle.sku,))
        self._insert_components(bundle)

    def update_active(self, bundle: Bundle) -> None:
        self._connection.execute("UPDATE bundles SET active = ? WHERE sku = ?", (int(bundle.active), bundle.sku))

    def component_graph(self) -> dict[str, tuple[BundleComponent, ...]]:
        """Components of every bundle."""
        rows = self._connection.execute(
            "SELECT bundle_sku, component_sku, quantity FROM bundle_components ORDER BY bundle_sku, line_no"
        ).fetchall()
        return _to_graph(rows)

    def component_graph_from(self, skus: Collection[str]) -> dict[str, tuple[BundleComponent, ...]]:
        """Components of the given bundles and of all bundles nested in them."""
        if not skus:
            return {}
        seeds = " UNION ".join("SELECT ?" for _ in skus)
        rows = self._connection.execute(
            f"WITH RECURSIVE reach (sku) AS ({seeds}"
            "  UNION"
            "  SELECT bc.component_sku FROM bundle_components bc JOIN reach r ON bc.bundle_sku = r.sku"
            ") "
            "SELECT bundle_sku, component_sku, quantity FROM bundle_components "
            "WHERE bundle_sku IN (SELECT sku FROM reach) ORDER BY bundle_sku, line_no",
            tuple(sorted(skus)),
        ).fetchall()
        return _to_graph(rows)

    def containing(self, sku: str) -> list[str]:
        """SKUs of all bundles that contain the item directly or indirectly, sorted."""
        rows = self._connection.execute(
            "WITH RECURSIVE parents (sku) AS ("
            "  SELECT bundle_sku FROM bundle_components WHERE component_sku = ?"
            "  UNION"
            "  SELECT bc.bundle_sku FROM bundle_components bc JOIN parents p ON bc.component_sku = p.sku"
            ") "
            "SELECT sku FROM parents ORDER BY sku",
            (sku,),
        )
        return [row["sku"] for row in rows]

    def _insert_components(self, bundle: Bundle) -> None:
        self._connection.executemany(
            "INSERT INTO bundle_components (bundle_sku, line_no, component_sku, quantity) VALUES (?, ?, ?, ?)",
            [
                (bundle.sku, line_no, component.sku, component.quantity)
                for line_no, component in enumerate(bundle.components, start=1)
            ],
        )


class CatalogItemRepository:
    """Queries that treat variants and bundles alike; both share one SKU namespace."""

    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection

    def exists(self, sku: str) -> bool:
        row = self._connection.execute(
            "SELECT 1 FROM variants WHERE sku = ? UNION ALL SELECT 1 FROM bundles WHERE sku = ?", (sku, sku)
        ).fetchone()
        return row is not None

    def active_flags(self, skus: Collection[str]) -> dict[str, bool]:
        """Whether each known SKU is active; unknown SKUs are missing from the result."""
        if not skus:
            return {}
        placeholders = ", ".join("?" for _ in skus)
        ordered = tuple(sorted(skus))
        rows = self._connection.execute(
            f"SELECT sku, active FROM variants WHERE sku IN ({placeholders}) "
            f"UNION ALL SELECT sku, active FROM bundles WHERE sku IN ({placeholders}) "
            "ORDER BY sku",
            ordered + ordered,
        )
        return {row["sku"]: bool(row["active"]) for row in rows}


def _to_category(row: sqlite3.Row) -> Category:
    return Category(row["code"], row["name"], row["parent_code"])


def _to_graph(rows: list[sqlite3.Row]) -> dict[str, tuple[BundleComponent, ...]]:
    graph: dict[str, list[BundleComponent]] = {}
    for row in rows:
        graph.setdefault(row["bundle_sku"], []).append(BundleComponent(row["component_sku"], row["quantity"]))
    return {sku: tuple(components) for sku, components in graph.items()}
