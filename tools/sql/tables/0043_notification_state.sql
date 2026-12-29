
CREATE TABLE IF NOT EXISTS notification_state (
    user_key    TEXT NOT NULL,
    nid         TEXT NOT NULL,
    state       TEXT NOT NULL,
    set_by      TEXT NOT NULL DEFAULT '',
    set_utc     TEXT NOT NULL,
    auto        INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (user_key, nid)
);

CREATE INDEX IF NOT EXISTS ix_notification_state_user ON notification_state (user_key, state);
