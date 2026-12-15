-- Super admin platform controls: settings, per-user feature switches, offers.
--
-- You normally do NOT run this by hand: app.py applies the same changes on startup
-- (db.create_all() for the tables, _add_missing_columns() for the columns).
-- Every new column is nullable, so existing rows keep working unchanged.

CREATE TABLE IF NOT EXISTS platform_setting (
    key        VARCHAR(50) PRIMARY KEY,
    value      TEXT NOT NULL,
    updated_at TIMESTAMP
);

CREATE TABLE IF NOT EXISTS feature_override (
    id         SERIAL PRIMARY KEY,
    user_id    INTEGER NOT NULL REFERENCES "user"(id) ON DELETE CASCADE,
    feature    VARCHAR(30) NOT NULL,
    enabled    BOOLEAN NOT NULL,
    expires_at TIMESTAMP,
    CONSTRAINT uq_feature_override UNIQUE (user_id, feature)
);

CREATE TABLE IF NOT EXISTS offer (
    id         SERIAL PRIMARY KEY,
    title      VARCHAR(100) NOT NULL,
    percent    INTEGER NOT NULL,
    plan       VARCHAR(20),
    period     VARCHAR(10),
    recurring  BOOLEAN NOT NULL,
    everyone   BOOLEAN NOT NULL,
    max_users  INTEGER,
    ends_at    TIMESTAMP,
    is_active  BOOLEAN NOT NULL,
    created_at TIMESTAMP NOT NULL
);

CREATE TABLE IF NOT EXISTS offer_recipient (
    id       SERIAL PRIMARY KEY,
    offer_id INTEGER NOT NULL REFERENCES offer(id) ON DELETE CASCADE,
    user_id  INTEGER NOT NULL REFERENCES "user"(id) ON DELETE CASCADE,
    CONSTRAINT uq_offer_recipient UNIQUE (offer_id, user_id)
);
CREATE INDEX IF NOT EXISTS ix_offer_recipient_user_id ON offer_recipient (user_id);

ALTER TABLE "user"       ADD COLUMN IF NOT EXISTS cell_line_limit INTEGER;
ALTER TABLE payment      ADD COLUMN IF NOT EXISTS offer_id INTEGER REFERENCES offer(id) ON DELETE SET NULL;
ALTER TABLE auto_renewal ADD COLUMN IF NOT EXISTS offer_id INTEGER REFERENCES offer(id) ON DELETE SET NULL;
