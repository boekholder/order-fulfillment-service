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
