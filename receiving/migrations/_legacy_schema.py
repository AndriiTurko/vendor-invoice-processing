"""Frozen SQLite schema shipped before the Django migration."""

import sqlite3


SCHEMA = """
CREATE TABLE IF NOT EXISTS vendors (
    id TEXT PRIMARY KEY NOT NULL,
    name TEXT NOT NULL UNIQUE,
    country TEXT NOT NULL,
    currency TEXT NOT NULL,
    ships_on_memo INTEGER NOT NULL CHECK (ships_on_memo IN (0, 1))
);
CREATE TABLE IF NOT EXISTS catalog (
    sku TEXT PRIMARY KEY NOT NULL,
    name TEXT NOT NULL,
    category TEXT NOT NULL,
    unit TEXT NOT NULL,
    serialized INTEGER NOT NULL CHECK (serialized IN (0, 1)),
    default_cost TEXT NOT NULL,
    on_hand TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS vendor_sku_map (
    vendor_id TEXT NOT NULL REFERENCES vendors(id),
    item_code TEXT NOT NULL,
    sku TEXT NOT NULL REFERENCES catalog(sku),
    PRIMARY KEY (vendor_id, item_code)
);
CREATE INDEX IF NOT EXISTS vendor_item_codes ON vendor_sku_map(item_code);
CREATE TABLE IF NOT EXISTS purchase_orders (
    po_number TEXT PRIMARY KEY NOT NULL,
    vendor_id TEXT NOT NULL REFERENCES vendors(id),
    order_date TEXT NOT NULL,
    currency TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('open', 'closed'))
);
CREATE TABLE IF NOT EXISTS po_lines (
    po_number TEXT NOT NULL REFERENCES purchase_orders(po_number),
    sku TEXT NOT NULL REFERENCES catalog(sku),
    qty_ordered TEXT NOT NULL,
    qty_received TEXT NOT NULL,
    unit_cost TEXT NOT NULL,
    PRIMARY KEY (po_number, sku)
);
CREATE INDEX IF NOT EXISTS po_lines_by_sku ON po_lines(sku);
CREATE TABLE IF NOT EXISTS invoices (
    id INTEGER PRIMARY KEY,
    filename TEXT NOT NULL,
    original BLOB NOT NULL,
    status TEXT NOT NULL CHECK (status IN (
        'ready', 'needs_review', 'duplicate', 'conflict', 'invalid', 'unsupported',
        'received', 'rejected'
    )),
    issues TEXT NOT NULL DEFAULT '[]',
    original_document TEXT NOT NULL DEFAULT '{}',
    document TEXT NOT NULL DEFAULT '{}',
    vendor_id TEXT REFERENCES vendors(id),
    invoice_number TEXT NOT NULL DEFAULT '',
    identity_claimed INTEGER NOT NULL DEFAULT 0 CHECK (identity_claimed IN (0, 1)),
    duplicate_of INTEGER REFERENCES invoices(id),
    version INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    CHECK (identity_claimed = 0 OR (vendor_id IS NOT NULL AND invoice_number <> ''))
);
CREATE UNIQUE INDEX IF NOT EXISTS claimed_invoice_identity
    ON invoices(vendor_id, invoice_number) WHERE identity_claimed = 1;
CREATE TRIGGER IF NOT EXISTS preserve_invoice_source
    BEFORE UPDATE OF original, original_document, filename ON invoices
    BEGIN
        SELECT RAISE(ABORT, 'Invoice source is immutable');
    END;
CREATE TABLE IF NOT EXISTS receipts (
    invoice_id INTEGER PRIMARY KEY REFERENCES invoices(id),
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);
CREATE TABLE IF NOT EXISTS receipt_lines (
    id INTEGER PRIMARY KEY,
    invoice_id INTEGER NOT NULL REFERENCES receipts(invoice_id),
    position INTEGER NOT NULL CHECK (position > 0),
    sku TEXT NOT NULL REFERENCES catalog(sku),
    quantity TEXT NOT NULL,
    unit TEXT NOT NULL,
    unit_cost TEXT NOT NULL,
    currency TEXT NOT NULL,
    po_number TEXT,
    UNIQUE (invoice_id, position),
    FOREIGN KEY (po_number, sku) REFERENCES po_lines(po_number, sku)
);
CREATE TABLE IF NOT EXISTS certificates (
    number TEXT PRIMARY KEY NOT NULL COLLATE NOCASE,
    receipt_line_id INTEGER NOT NULL REFERENCES receipt_lines(id)
);
CREATE TABLE IF NOT EXISTS seed_state (
    id INTEGER PRIMARY KEY CHECK (id = 1)
);
"""


def _statements():
    statement = ""
    for line in SCHEMA.splitlines(keepends=True):
        statement += line
        if sqlite3.complete_statement(statement):
            yield statement
            statement = ""
    if statement.strip():
        raise ValueError("Incomplete receiving schema")


def _schema_objects(cursor):
    return cursor.execute(
        "SELECT type, name, tbl_name, sql FROM main.sqlite_schema"
    ).fetchall()


def adopt_or_create(apps, schema_editor):
    """Recognize the original DDL before adopting it without writes."""
    connection = schema_editor.connection
    if connection.vendor != "sqlite":
        raise RuntimeError("The receiving migration requires SQLite.")

    expected_db = sqlite3.connect(":memory:")
    try:
        expected_db.executescript(SCHEMA)
        expected = set(_schema_objects(expected_db))
    finally:
        expected_db.close()

    related_names = {name.lower() for _, name, _, _ in expected}
    with connection.cursor() as cursor:
        actual = {
            entry for entry in _schema_objects(cursor)
            if entry[1].lower() in related_names or entry[2].lower() in related_names
        }
        if not actual:
            for statement in _statements():
                schema_editor.execute(statement)
            return
        if actual != expected:
            changed = sorted({entry[1] for entry in actual.symmetric_difference(expected)})
            raise RuntimeError(
                "Cannot adopt a partial or changed receiving database. "
                f"Schema differs for {', '.join(changed)}."
            )

        for object_type, name, _, _ in sorted(expected):
            if object_type != "table":
                continue
            quoted = connection.ops.quote_name(name)
            cursor.execute(f"PRAGMA main.foreign_key_check({quoted})")
            if cursor.fetchone() is not None:
                raise RuntimeError(f"Cannot adopt receiving database with broken foreign keys in {name}.")
