-- Super admin: platform control columns and the audit log.
--
-- You normally do NOT run this by hand: app.py applies the same changes on startup
-- (_add_missing_columns() for the columns, db.create_all() for audit_log).
-- It is kept as a record, and for running manually against Postgres if needed.
-- Every column has a default, so existing rows keep working unchanged.

ALTER TABLE "user" ADD COLUMN IF NOT EXISTS is_banned            BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE "user" ADD COLUMN IF NOT EXISTS banned_reason        VARCHAR(255);
ALTER TABLE "user" ADD COLUMN IF NOT EXISTS last_login_at        TIMESTAMP;
ALTER TABLE "user" ADD COLUMN IF NOT EXISTS must_reset_password  BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE "user" ADD COLUMN IF NOT EXISTS totp_secret          VARCHAR(64);

ALTER TABLE workspace ADD COLUMN IF NOT EXISTS is_active         BOOLEAN NOT NULL DEFAULT TRUE;
ALTER TABLE workspace ADD COLUMN IF NOT EXISTS suspended_reason  VARCHAR(255);
ALTER TABLE workspace ADD COLUMN IF NOT EXISTS deleted_at        TIMESTAMP;

ALTER TABLE subscription ADD COLUMN IF NOT EXISTS status        VARCHAR(20) NOT NULL DEFAULT 'active';
ALTER TABLE subscription ADD COLUMN IF NOT EXISTS cancelled_at  TIMESTAMP;

CREATE TABLE IF NOT EXISTS audit_log (
    id          SERIAL PRIMARY KEY,
    actor_id    INTEGER REFERENCES "user"(id) ON DELETE SET NULL,
    action      VARCHAR(50) NOT NULL,
    target_type VARCHAR(30),
    target_id   INTEGER,
    details     TEXT,
    ip_address  VARCHAR(45),
    created_at  TIMESTAMP NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS ix_audit_log_actor_id   ON audit_log (actor_id);
CREATE INDEX IF NOT EXISTS ix_audit_log_action     ON audit_log (action);
CREATE INDEX IF NOT EXISTS ix_audit_log_created_at ON audit_log (created_at);
