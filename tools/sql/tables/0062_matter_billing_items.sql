
CREATE TABLE IF NOT EXISTS matter_billing_items (
    item_id TEXT PRIMARY KEY,
    matter_id TEXT NOT NULL,
    item_date TEXT NOT NULL,
    category TEXT NOT NULL,
    description TEXT NOT NULL,
    quantity TEXT NOT NULL DEFAULT '1',
    minutes INTEGER NOT NULL DEFAULT 0,
    rate TEXT NOT NULL,
    net_amount TEXT NOT NULL,
    vat_amount TEXT NOT NULL,
    work_id TEXT,
    case_ref TEXT,
    source_file TEXT,
    client_name TEXT,
    created_at TEXT NOT NULL,
    party TEXT,
    document_url TEXT,
    linked_item_id TEXT,
    schedule INTEGER,
    tbc_category TEXT,
    removed_utc TEXT,
    removed_by TEXT,
    restored_utc TEXT,
    restored_by TEXT
);

CREATE INDEX IF NOT EXISTS idx_matter_billing_items_matter ON matter_billing_items (matter_id, item_date);

CREATE UNIQUE INDEX IF NOT EXISTS ux_matter_billing_items_work ON matter_billing_items
    (matter_id, work_id, COALESCE(tbc_category, category)) WHERE work_id IS NOT NULL AND work_id <> '';

SELECT clientdb_change_log_attach_table('matter_billing_items');
