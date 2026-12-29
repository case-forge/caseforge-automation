
CREATE TABLE IF NOT EXISTS matter_virtual_scans (
    scan_id         TEXT    PRIMARY KEY,
    matter_id        INTEGER NOT NULL,
    document_id      TEXT    NOT NULL,
    document_title   TEXT    NOT NULL,
    date_received    TEXT    NOT NULL,
    pressed_by       TEXT    NOT NULL DEFAULT '',
    pressed_utc      TEXT    NOT NULL,
    filed_path       TEXT    NOT NULL DEFAULT '',
    filed_url        TEXT    NOT NULL DEFAULT '',
    billing_item_id  TEXT    NOT NULL DEFAULT '',
    billing_note     TEXT    NOT NULL DEFAULT '',
    pages            INTEGER NULL,
    text_chars       INTEGER NULL,
    status           TEXT    NOT NULL DEFAULT 'filed',
    undone_by        TEXT    NOT NULL DEFAULT '',
    undone_utc       TEXT    NULL,
    moved_to         TEXT    NOT NULL DEFAULT '',
    copies           INTEGER NOT NULL DEFAULT 1
);

CREATE INDEX IF NOT EXISTS ix_matter_virtual_scans_matter ON matter_virtual_scans (matter_id, pressed_utc);
CREATE INDEX IF NOT EXISTS ix_matter_virtual_scans_document ON matter_virtual_scans (matter_id, document_id, date_received);

CREATE TABLE IF NOT EXISTS common_document_titles (
    title_id     TEXT PRIMARY KEY,
    title        TEXT NOT NULL,
    added_by     TEXT NOT NULL DEFAULT '',
    added_utc    TEXT NOT NULL,
    removed_by   TEXT NOT NULL DEFAULT '',
    removed_utc  TEXT NULL
);

SELECT clientdb_change_log_attach_table('matter_virtual_scans');
SELECT clientdb_change_log_attach_table('common_document_titles');
