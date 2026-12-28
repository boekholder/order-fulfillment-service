CREATE TABLE IF NOT EXISTS outbox (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    event_type      TEXT    NOT NULL,
    aggregate_id    TEXT    NOT NULL,
    occurred_at     TEXT    NOT NULL,
    payload         TEXT    NOT NULL,
    dispatched_at   TEXT,
    attempts        INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    next_attempt_at TEXT,
    last_error      TEXT,
    dead_at         TEXT,
    CHECK (dispatched_at IS NULL OR dead_at IS NULL)
);

CREATE INDEX IF NOT EXISTS ix_outbox_pending ON outbox (id) WHERE dispatched_at IS NULL;
CREATE INDEX IF NOT EXISTS ix_outbox_open_by_aggregate ON outbox (aggregate_id, id) WHERE dispatched_at IS NULL;

CREATE TABLE IF NOT EXISTS outbox_deliveries (
    outbox_id    INTEGER NOT NULL REFERENCES outbox (id),
    handler      TEXT    NOT NULL,
    delivered_at TEXT    NOT NULL,
    PRIMARY KEY (outbox_id, handler)
);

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
    status     TEXT NOT NULL CHECK (status IN ('ACTIVE', 'CONFIRMED', 'RELEASED', 'EXPIRED', 'FULFILLED')),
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
    fulfilled      INTEGER NOT NULL DEFAULT 0 CHECK (fulfilled IN (0, 1)),
    PRIMARY KEY (reservation_id, line_no)
);

CREATE TABLE IF NOT EXISTS shipping_hubs (
    code TEXT PRIMARY KEY,
    name TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS shipping_lanes (
    origin       TEXT    NOT NULL REFERENCES shipping_hubs (code),
    destination  TEXT    NOT NULL REFERENCES shipping_hubs (code),
    cost_cents   INTEGER NOT NULL CHECK (cost_cents >= 0),
    currency     TEXT    NOT NULL,
    transit_days INTEGER NOT NULL CHECK (transit_days >= 0),
    PRIMARY KEY (origin, destination),
    CHECK (origin <> destination)
);

CREATE TABLE IF NOT EXISTS dispatch_points (
    warehouse_code TEXT PRIMARY KEY REFERENCES warehouses (code),
    hub_code       TEXT NOT NULL REFERENCES shipping_hubs (code),
    time_zone      TEXT NOT NULL,
    cutoff         TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS delivery_zones (
    code          TEXT    PRIMARY KEY,
    name          TEXT    NOT NULL,
    hub_code      TEXT    NOT NULL REFERENCES shipping_hubs (code),
    delivery_days INTEGER NOT NULL CHECK (delivery_days >= 1)
);

CREATE TABLE IF NOT EXISTS tariff_brackets (
    max_grams   INTEGER PRIMARY KEY CHECK (max_grams > 0),
    price_cents INTEGER NOT NULL CHECK (price_cents >= 0),
    currency    TEXT    NOT NULL
);

CREATE TABLE IF NOT EXISTS shipping_holidays (
    day  TEXT PRIMARY KEY,
    name TEXT NOT NULL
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

CREATE TABLE IF NOT EXISTS price_lists (
    code        TEXT    PRIMARY KEY,
    name        TEXT    NOT NULL,
    currency    TEXT    NOT NULL,
    priority    INTEGER NOT NULL CHECK (priority >= 0),
    valid_from  TEXT    NOT NULL,
    valid_until TEXT,
    CHECK (valid_until IS NULL OR valid_until > valid_from)
);

CREATE TABLE IF NOT EXISTS prices (
    price_list_code  TEXT    NOT NULL REFERENCES price_lists (code),
    sku              TEXT    NOT NULL,
    unit_price_cents INTEGER NOT NULL CHECK (unit_price_cents >= 0),
    PRIMARY KEY (price_list_code, sku)
);

CREATE INDEX IF NOT EXISTS ix_prices_sku ON prices (sku);

CREATE TABLE IF NOT EXISTS tax_rates (
    category_code TEXT    PRIMARY KEY REFERENCES categories (code),
    rate_bp       INTEGER NOT NULL CHECK (rate_bp BETWEEN 0 AND 10000)
);

CREATE TABLE IF NOT EXISTS exchange_rates (
    source_currency TEXT NOT NULL,
    target_currency TEXT NOT NULL,
    rate            TEXT NOT NULL,
    PRIMARY KEY (source_currency, target_currency),
    CHECK (source_currency <> target_currency)
);

CREATE TABLE IF NOT EXISTS discount_rules (
    code               TEXT    PRIMARY KEY,
    name               TEXT    NOT NULL,
    scope              TEXT    NOT NULL CHECK (scope IN ('ITEM', 'CATEGORY', 'ORDER')),
    kind               TEXT    NOT NULL CHECK (kind IN ('PERCENTAGE', 'FIXED_AMOUNT')),
    target             TEXT,
    percent_bp         INTEGER,
    amount_cents       INTEGER,
    currency           TEXT,
    priority           INTEGER NOT NULL CHECK (priority >= 0),
    exclusive          INTEGER NOT NULL CHECK (exclusive IN (0, 1)),
    min_quantity       INTEGER NOT NULL CHECK (min_quantity >= 1),
    min_subtotal_cents INTEGER,
    coupon_code        TEXT    UNIQUE,
    valid_from         TEXT    NOT NULL,
    valid_until        TEXT,
    CHECK (valid_until IS NULL OR valid_until > valid_from)
);

CREATE TABLE IF NOT EXISTS orders (
    id                  TEXT    PRIMARY KEY,
    status              TEXT    NOT NULL CHECK (status IN
                                    ('PLACED', 'PAID', 'PARTIALLY_SHIPPED', 'SHIPPED', 'DELIVERED', 'CANCELLED')),
    currency            TEXT    NOT NULL,
    coupon_code         TEXT,
    reservation_id      TEXT    NOT NULL REFERENCES reservations (id),
    destination         TEXT    NOT NULL REFERENCES delivery_zones (code),
    placed_at           TEXT    NOT NULL,
    updated_at          TEXT    NOT NULL,
    version             INTEGER NOT NULL CHECK (version >= 1),
    cancellation_reason TEXT CHECK (cancellation_reason IN
                                    ('CUSTOMER_REQUEST', 'PAYMENT_DECLINED', 'RESERVATION_EXPIRED')),
    CHECK ((status = 'CANCELLED') = (cancellation_reason IS NOT NULL))
);

CREATE INDEX IF NOT EXISTS ix_orders_status_placed ON orders (status, placed_at);
CREATE INDEX IF NOT EXISTS ix_orders_placed ON orders (placed_at);

CREATE TABLE IF NOT EXISTS order_lines (
    order_id             TEXT    NOT NULL REFERENCES orders (id),
    line_no              INTEGER NOT NULL CHECK (line_no >= 1),
    sku                  TEXT    NOT NULL,
    quantity             INTEGER NOT NULL CHECK (quantity > 0),
    unit_price_cents     INTEGER NOT NULL CHECK (unit_price_cents >= 0),
    line_discount_cents  INTEGER NOT NULL CHECK (line_discount_cents >= 0),
    order_discount_cents INTEGER NOT NULL CHECK (order_discount_cents >= 0),
    tax_rate_bp          INTEGER NOT NULL CHECK (tax_rate_bp BETWEEN 0 AND 10000),
    tax_cents            INTEGER NOT NULL CHECK (tax_cents >= 0),
    PRIMARY KEY (order_id, line_no),
    UNIQUE (order_id, sku)
);

CREATE TABLE IF NOT EXISTS order_line_parts (
    order_id TEXT    NOT NULL,
    line_no  INTEGER NOT NULL,
    sku      TEXT    NOT NULL,
    quantity INTEGER NOT NULL CHECK (quantity > 0),
    shipped  INTEGER NOT NULL DEFAULT 0 CHECK (shipped BETWEEN 0 AND quantity),
    PRIMARY KEY (order_id, line_no, sku),
    FOREIGN KEY (order_id, line_no) REFERENCES order_lines (order_id, line_no)
);

CREATE TABLE IF NOT EXISTS payments (
    id                TEXT    PRIMARY KEY,
    order_id          TEXT    NOT NULL REFERENCES orders (id),
    status            TEXT    NOT NULL CHECK (status IN ('CAPTURED', 'PARTIALLY_REFUNDED', 'REFUNDED', 'DECLINED')),
    currency          TEXT    NOT NULL,
    amount_cents      INTEGER NOT NULL CHECK (amount_cents >= 0),
    idempotency_key   TEXT    NOT NULL UNIQUE,
    gateway_reference TEXT    UNIQUE,
    decline_reason    TEXT,
    created_at        TEXT    NOT NULL,
    updated_at        TEXT    NOT NULL,
    version           INTEGER NOT NULL CHECK (version >= 1),
    CHECK ((status = 'DECLINED') = (decline_reason IS NOT NULL)),
    CHECK ((status = 'DECLINED') = (gateway_reference IS NULL))
);

CREATE UNIQUE INDEX IF NOT EXISTS ux_payments_order_captured ON payments (order_id) WHERE status <> 'DECLINED';
CREATE INDEX IF NOT EXISTS ix_payments_order ON payments (order_id, created_at);
CREATE INDEX IF NOT EXISTS ix_payments_created ON payments (created_at);

CREATE TABLE IF NOT EXISTS payment_lines (
    payment_id   TEXT    NOT NULL REFERENCES payments (id),
    line_no      INTEGER NOT NULL CHECK (line_no >= 1),
    amount_cents INTEGER NOT NULL CHECK (amount_cents >= 0),
    PRIMARY KEY (payment_id, line_no)
);

CREATE TABLE IF NOT EXISTS refunds (
    id              TEXT    PRIMARY KEY,
    payment_id      TEXT    NOT NULL REFERENCES payments (id),
    amount_cents    INTEGER NOT NULL CHECK (amount_cents > 0),
    reason          TEXT    NOT NULL CHECK (reason IN ('GOODWILL', 'RETURNED_GOODS', 'ORDER_CANCELLED')),
    idempotency_key TEXT    NOT NULL UNIQUE,
    created_at      TEXT    NOT NULL
);

CREATE INDEX IF NOT EXISTS ix_refunds_payment ON refunds (payment_id, created_at);
CREATE INDEX IF NOT EXISTS ix_refunds_created ON refunds (created_at);

CREATE TABLE IF NOT EXISTS refund_lines (
    refund_id    TEXT    NOT NULL REFERENCES refunds (id),
    line_no      INTEGER NOT NULL CHECK (line_no >= 1),
    amount_cents INTEGER NOT NULL CHECK (amount_cents >= 0),
    PRIMARY KEY (refund_id, line_no)
);

CREATE TABLE IF NOT EXISTS shipments (
    id               TEXT    PRIMARY KEY,
    order_id         TEXT    NOT NULL REFERENCES orders (id),
    warehouse_code   TEXT    NOT NULL REFERENCES warehouses (code),
    zone_code        TEXT    NOT NULL REFERENCES delivery_zones (code),
    status           TEXT    NOT NULL CHECK (status IN ('IN_TRANSIT', 'DELIVERED')),
    actual_grams     INTEGER NOT NULL CHECK (actual_grams > 0),
    volumetric_grams INTEGER NOT NULL CHECK (volumetric_grams > 0),
    cost_cents       INTEGER NOT NULL CHECK (cost_cents >= 0),
    currency         TEXT    NOT NULL,
    dispatched_at    TEXT    NOT NULL,
    dispatch_date    TEXT    NOT NULL,
    promised_date    TEXT    NOT NULL,
    delivered_at     TEXT,
    UNIQUE (order_id, warehouse_code),
    CHECK (promised_date > dispatch_date),
    CHECK ((status = 'DELIVERED') = (delivered_at IS NOT NULL))
);

CREATE INDEX IF NOT EXISTS ix_shipments_dispatched ON shipments (dispatched_at);

CREATE TABLE IF NOT EXISTS shipment_lines (
    shipment_id TEXT    NOT NULL REFERENCES shipments (id),
    line_no     INTEGER NOT NULL CHECK (line_no >= 1),
    sku         TEXT    NOT NULL,
    quantity    INTEGER NOT NULL CHECK (quantity > 0),
    PRIMARY KEY (shipment_id, line_no),
    UNIQUE (shipment_id, sku)
);

CREATE TABLE IF NOT EXISTS shipment_route (
    shipment_id TEXT    NOT NULL REFERENCES shipments (id),
    position    INTEGER NOT NULL CHECK (position >= 1),
    hub_code    TEXT    NOT NULL REFERENCES shipping_hubs (code),
    PRIMARY KEY (shipment_id, position)
);
