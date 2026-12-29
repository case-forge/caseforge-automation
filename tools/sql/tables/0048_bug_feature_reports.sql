
CREATE TABLE IF NOT EXISTS bug_feature_reports (
    report_id    TEXT PRIMARY KEY,
    kind         TEXT NOT NULL,
    note         TEXT NOT NULL,
    reporter     TEXT NOT NULL,
    page         TEXT NOT NULL DEFAULT '',
    build        TEXT NOT NULL DEFAULT '',
    created_utc  TEXT NOT NULL,
    status       TEXT NOT NULL DEFAULT 'open',
    done_by      TEXT NOT NULL DEFAULT '',
    done_utc     TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS ix_bug_feature_reports_created ON bug_feature_reports (created_utc);
