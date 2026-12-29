
ALTER TABLE matter_hearings ADD COLUMN IF NOT EXISTS hearing_end_date TEXT NOT NULL DEFAULT '';
ALTER TABLE matter_hearings ADD COLUMN IF NOT EXISTS hearing_dates    TEXT NOT NULL DEFAULT '';
