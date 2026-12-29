
CREATE TABLE IF NOT EXISTS matter_milestones (
    matter_id     TEXT NOT NULL,
    milestone     TEXT NOT NULL,
    at_utc        TEXT NOT NULL DEFAULT '',
    source        TEXT NOT NULL DEFAULT '',
    set_by        TEXT NOT NULL DEFAULT '',
    recorded_utc  TEXT NOT NULL,
    PRIMARY KEY (matter_id, milestone)
);

CREATE INDEX IF NOT EXISTS ix_matter_milestones_milestone ON matter_milestones (milestone, at_utc);
