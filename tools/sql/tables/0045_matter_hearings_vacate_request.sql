
ALTER TABLE matter_hearings ADD COLUMN IF NOT EXISTS vacate_kind            TEXT    NOT NULL DEFAULT '';
ALTER TABLE matter_hearings ADD COLUMN IF NOT EXISTS replaced_by_hearing_id INTEGER NULL;
ALTER TABLE matter_hearings ADD COLUMN IF NOT EXISTS request_state          TEXT    NOT NULL DEFAULT '';
ALTER TABLE matter_hearings ADD COLUMN IF NOT EXISTS request_reason         TEXT    NOT NULL DEFAULT '';
UPDATE matter_hearings SET status = 'vacated', vacate_kind = 'cancelled' WHERE status = 'cancelled';
DROP INDEX IF EXISTS ux_matter_hearings_case_date;
CREATE UNIQUE INDEX IF NOT EXISTS ux_matter_hearings_case_date_live ON matter_hearings (case_ref, hearing_date) WHERE case_ref <> '' AND status = 'scheduled';
