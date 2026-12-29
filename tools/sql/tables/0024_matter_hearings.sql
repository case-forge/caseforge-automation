
CREATE TABLE IF NOT EXISTS matter_hearings (
    hearing_id           SERIAL  PRIMARY KEY,
    hearing_uid          TEXT    NOT NULL,
    matter_id            INTEGER NULL REFERENCES matters (matter_id) ON DELETE SET NULL,
    case_ref             TEXT    NOT NULL DEFAULT '',
    hearing_date         TEXT    NOT NULL,
    hearing_time         TEXT    NULL,
    duration_minutes     INTEGER NOT NULL DEFAULT 60,
    hearing_type         TEXT    NOT NULL DEFAULT '',
    order_types          TEXT    NOT NULL DEFAULT '',
    is_final             INTEGER NOT NULL DEFAULT 0,
    court                TEXT    NOT NULL DEFAULT '',
    mode                 TEXT    NOT NULL DEFAULT '',
    join_url             TEXT    NOT NULL DEFAULT '',
    applicant            TEXT    NOT NULL DEFAULT '',
    respondent           TEXT    NOT NULL DEFAULT '',
    status               TEXT    NOT NULL DEFAULT 'scheduled',
    review_state         TEXT    NOT NULL DEFAULT 'ok',
    review_reason        TEXT    NOT NULL DEFAULT '',
    confidence           REAL    NULL,
    source_kind          TEXT    NOT NULL DEFAULT 'manual',
    source_message_id    TEXT    NOT NULL DEFAULT '',
    source_subject       TEXT    NOT NULL DEFAULT '',
    source_received_utc  TEXT    NOT NULL DEFAULT '',
    source_web_link      TEXT    NOT NULL DEFAULT '',
    notes                TEXT    NOT NULL DEFAULT '',
    human_edited         INTEGER NOT NULL DEFAULT 0,
    created_utc          TEXT    NOT NULL,
    updated_utc          TEXT    NOT NULL,
    updated_by           TEXT    NOT NULL DEFAULT ''
);

CREATE UNIQUE INDEX IF NOT EXISTS ux_matter_hearings_uid ON matter_hearings (hearing_uid);

CREATE INDEX IF NOT EXISTS ix_matter_hearings_date ON matter_hearings (hearing_date);
CREATE INDEX IF NOT EXISTS ix_matter_hearings_matter ON matter_hearings (matter_id);
CREATE INDEX IF NOT EXISTS ix_matter_hearings_review ON matter_hearings (review_state);

CREATE TABLE IF NOT EXISTS matter_hearing_events (
    event_id           SERIAL  PRIMARY KEY,
    hearing_id         INTEGER NOT NULL REFERENCES matter_hearings (hearing_id) ON DELETE CASCADE,
    at_utc             TEXT    NOT NULL,
    actor              TEXT    NOT NULL,
    action             TEXT    NOT NULL,
    before_json        TEXT    NOT NULL DEFAULT '',
    after_json         TEXT    NOT NULL DEFAULT '',
    source_message_id  TEXT    NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS ix_matter_hearing_events_hearing ON matter_hearing_events (hearing_id, at_utc);

CREATE TABLE IF NOT EXISTS matter_hearing_leads (
    lead_id              SERIAL  PRIMARY KEY,
    source_message_id    TEXT    NOT NULL,
    source_subject       TEXT    NOT NULL DEFAULT '',
    source_received_utc  TEXT    NOT NULL DEFAULT '',
    source_web_link      TEXT    NOT NULL DEFAULT '',
    reason               TEXT    NOT NULL DEFAULT '',
    state                TEXT    NOT NULL DEFAULT 'open',
    created_utc          TEXT    NOT NULL,
    updated_utc          TEXT    NOT NULL,
    updated_by           TEXT    NOT NULL DEFAULT ''
);

CREATE UNIQUE INDEX IF NOT EXISTS ux_matter_hearing_leads_message ON matter_hearing_leads (source_message_id);
