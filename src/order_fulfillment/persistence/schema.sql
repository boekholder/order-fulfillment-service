CREATE TABLE IF NOT EXISTS outbox (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    event_type   TEXT    NOT NULL,
    aggregate_id TEXT    NOT NULL,
    occurred_at  TEXT    NOT NULL,
    payload      TEXT    NOT NULL,
    dispatched_at TEXT
);

CREATE INDEX IF NOT EXISTS ix_outbox_pending ON outbox (id) WHERE dispatched_at IS NULL;

CREATE TABLE IF NOT EXISTS warehouses (
    code     TEXT    PRIMARY KEY,
    name     TEXT    NOT NULL,
    priority INTEGER NOT NULL CHECK (priority >= 0)
);

CREATE TABLE IF NOT EXISTS stock_levels (
    warehouse_code TEXT    NOT NULL REFERENCES warehouses (code),
    sku            TEXT    NOT NULL,
    on_hand        INTEGER NOT NULL CHECK (on_hand >= 0),
    reserved       INTEGER NOT NULL DEFAULT 0 CHECK (reserved >= 0),
    PRIMARY KEY (warehouse_code, sku)
);

CREATE INDEX IF NOT EXISTS ix_stock_levels_sku ON stock_levels (sku);

CREATE TABLE IF NOT EXISTS reservations (
    id         TEXT PRIMARY KEY,
    order_ref  TEXT NOT NULL,
    status     TEXT NOT NULL CHECK (status IN ('ACTIVE', 'RELEASED', 'EXPIRED', 'FULFILLED')),
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS ix_reservations_order_ref ON reservations (order_ref);
CREATE INDEX IF NOT EXISTS ix_reservations_active_expiry ON reservations (expires_at) WHERE status = 'ACTIVE';

CREATE TABLE IF NOT EXISTS reservation_lines (
    reservation_id TEXT    NOT NULL REFERENCES reservations (id),
    line_no        INTEGER NOT NULL,
    sku            TEXT    NOT NULL,
    warehouse_code TEXT    NOT NULL REFERENCES warehouses (code),
    quantity       INTEGER NOT NULL CHECK (quantity > 0),
    PRIMARY KEY (reservation_id, line_no)
);

CREATE TABLE IF NOT EXISTS categories (
    code        TEXT PRIMARY KEY,
    name        TEXT NOT NULL,
    parent_code TEXT REFERENCES categories (code),
    CHECK (parent_code IS NULL OR parent_code <> code)
);

CREATE TABLE IF NOT EXISTS products (
    code          TEXT PRIMARY KEY,
    name          TEXT NOT NULL,
    category_code TEXT NOT NULL REFERENCES categories (code)
);

CREATE TABLE IF NOT EXISTS product_attributes (
    product_code TEXT    NOT NULL REFERENCES products (code),
    position     INTEGER NOT NULL,
    name         TEXT    NOT NULL,
    PRIMARY KEY (product_code, position),
    UNIQUE (product_code, name)
);

CREATE TABLE IF NOT EXISTS variants (
    sku          TEXT    PRIMARY KEY,
    product_code TEXT    NOT NULL REFERENCES products (code),
    weight_grams INTEGER NOT NULL CHECK (weight_grams > 0),
    length_mm    INTEGER NOT NULL CHECK (length_mm > 0),
    width_mm     INTEGER NOT NULL CHECK (width_mm > 0),
    height_mm    INTEGER NOT NULL CHECK (height_mm > 0),
    active       INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1))
);

CREATE INDEX IF NOT EXISTS ix_variants_product ON variants (product_code);

CREATE TABLE IF NOT EXISTS variant_attributes (
    sku      TEXT    NOT NULL REFERENCES variants (sku),
    position INTEGER NOT NULL,
    name     TEXT    NOT NULL,
    value    TEXT    NOT NULL,
    PRIMARY KEY (sku, position)
);

CREATE TABLE IF NOT EXISTS bundles (
    sku           TEXT    PRIMARY KEY,
    name          TEXT    NOT NULL,
    category_code TEXT    NOT NULL REFERENCES categories (code),
    active        INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1))
);

CREATE TABLE IF NOT EXISTS bundle_components (
    bundle_sku    TEXT    NOT NULL REFERENCES bundles (sku),
    line_no       INTEGER NOT NULL,
    component_sku TEXT    NOT NULL,
    quantity      INTEGER NOT NULL CHECK (quantity > 0),
    PRIMARY KEY (bundle_sku, line_no),
    UNIQUE (bundle_sku, component_sku)
);

CREATE INDEX IF NOT EXISTS ix_bundle_components_component ON bundle_components (component_sku);
