-- Culture schedule: the next planned observation and its email reminder.
--
-- You normally do NOT run this by hand: app.py applies the same changes on startup
-- (_add_missing_columns()). Existing cultures keep working: no next observation, reminders on.

ALTER TABLE culture ADD COLUMN IF NOT EXISTS next_observation  TIMESTAMP;
ALTER TABLE culture ADD COLUMN IF NOT EXISTS reminder_email    BOOLEAN NOT NULL DEFAULT TRUE;
ALTER TABLE culture ADD COLUMN IF NOT EXISTS reminder_sent_for TIMESTAMP;

-- Cultures that already had a next observation planned on their latest observation
UPDATE culture c SET next_observation = o.next_observation
FROM (SELECT DISTINCT ON (culture_id) culture_id, next_observation
      FROM culture_observation ORDER BY culture_id, observation_date DESC) o
WHERE o.culture_id = c.id AND c.next_observation IS NULL AND o.next_observation > NOW();
