-- Feedback from users (Help & feedback page), answered from the super admin console.
--
-- You normally do NOT run this by hand: app.py creates the table on startup (db.create_all()).

CREATE TABLE IF NOT EXISTS feedback (
    id         SERIAL PRIMARY KEY,
    user_id    INTEGER NOT NULL REFERENCES "user"(id) ON DELETE CASCADE,
    category   VARCHAR(20) NOT NULL DEFAULT 'other',
    subject    VARCHAR(150) NOT NULL,
    message    TEXT NOT NULL,
    rating     INTEGER,
    page       VARCHAR(255),
    status     VARCHAR(20) NOT NULL DEFAULT 'new',
    reply      TEXT,
    replied_at TIMESTAMP,
    replied_by INTEGER REFERENCES "user"(id) ON DELETE SET NULL,
    created_at TIMESTAMP NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS ix_feedback_user_id ON feedback (user_id);
CREATE INDEX IF NOT EXISTS ix_feedback_status ON feedback (status);
CREATE INDEX IF NOT EXISTS ix_feedback_created_at ON feedback (created_at);
