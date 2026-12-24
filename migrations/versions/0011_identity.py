"""Invite-only password enrollment and independently revocable sessions."""

from alembic import op

revision = "0011_identity"
down_revision = "0010_gates"


def upgrade() -> None:
    for statement in (
        """ALTER TABLE config.accounts ALTER COLUMN login_hash DROP NOT NULL,
        ADD password_hash text, ADD CONSTRAINT one_login CHECK(num_nonnulls(login_hash,password_hash)=1)""",
        """ALTER TABLE config.sessions ADD public_id uuid NOT NULL UNIQUE DEFAULT gen_random_uuid(),
        ADD created_at timestamptz NOT NULL DEFAULT now()""",
        "CREATE INDEX sessions_account ON config.sessions(account_id,expires_at)",
        """CREATE TABLE config.identity_codes(email text PRIMARY KEY,code_hash text UNIQUE NOT NULL,
        purpose text NOT NULL CHECK(purpose IN ('invite','reset')),workspace text,expires_at timestamptz NOT NULL,
        CHECK((purpose='invite')=(workspace IS NOT NULL)))""",
        """CREATE TABLE config.login_limits(bucket text PRIMARY KEY,attempts int NOT NULL, expires_at timestamptz NOT NULL)""",
        "CREATE INDEX login_expiry ON config.login_limits(expires_at)",
    ):
        op.execute(statement)


def downgrade() -> None:
    op.execute("""DO $$ BEGIN IF EXISTS(SELECT FROM config.accounts WHERE password_hash IS NOT NULL)
        OR EXISTS(SELECT FROM config.identity_codes) THEN RAISE EXCEPTION 'Identity data exists'; END IF; END $$""")
    op.execute("DROP TABLE config.identity_codes,config.login_limits")
    op.execute("DROP INDEX config.sessions_account")
    op.execute(
        "ALTER TABLE config.sessions DROP COLUMN public_id,DROP COLUMN created_at"
    )
    op.execute(
        "ALTER TABLE config.accounts DROP CONSTRAINT one_login,DROP COLUMN password_hash,ALTER COLUMN login_hash SET NOT NULL"
    )
