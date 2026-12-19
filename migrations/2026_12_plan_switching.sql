-- Plan switching: a plan can start now (with the unused paid time of the old plan carried over at its value)
-- or when the current plan ends.
--
-- You normally do NOT run this by hand: app.py applies the same changes on startup
-- (_add_missing_columns()). Existing accounts are unaffected: nothing is scheduled.

ALTER TABLE subscription ADD COLUMN IF NOT EXISTS next_plan      VARCHAR(20);
ALTER TABLE subscription ADD COLUMN IF NOT EXISTS next_starts_at TIMESTAMP;
ALTER TABLE subscription ADD COLUMN IF NOT EXISTS next_ends_at   TIMESTAMP;

ALTER TABLE payment ADD COLUMN IF NOT EXISTS starts_later  BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE payment ADD COLUMN IF NOT EXISTS carried_value INTEGER NOT NULL DEFAULT 0;

ALTER TABLE auto_renewal ADD COLUMN IF NOT EXISTS starts_at TIMESTAMP;
