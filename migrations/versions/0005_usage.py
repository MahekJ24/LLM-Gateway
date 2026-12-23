"""Retain the price selected at dispatch and the resulting USD estimate."""

from alembic import op

revision = "0005_usage"
down_revision = "0004_rules"


def upgrade() -> None:
    op.execute("""CREATE TABLE config.pricing (
        version bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        model_id text NOT NULL REFERENCES config.models,
        effective_at timestamptz NOT NULL DEFAULT clock_timestamp(),
        input_rate numeric(18,6) NOT NULL CHECK(input_rate>=0 AND input_rate<'NaN'),
        output_rate numeric(18,6) NOT NULL CHECK(output_rate>=0 AND output_rate<'NaN'),
        UNIQUE(model_id,version))""")
    op.execute("""ALTER TABLE operational.request_attempts
        ADD pricing_version bigint,
        ADD estimated_usd numeric(40,12) CHECK(estimated_usd IS NULL OR (estimated_usd>=0 AND pricing_version IS NOT NULL)),
        ADD FOREIGN KEY(model_id,pricing_version) REFERENCES config.pricing(model_id,version)""")


def downgrade() -> None:
    op.execute("""DO $$ BEGIN IF EXISTS(SELECT 1 FROM config.pricing)
    THEN RAISE EXCEPTION 'Refusing to discard historical prices'; END IF; END $$""")
    op.execute(
        "ALTER TABLE operational.request_attempts DROP COLUMN estimated_usd,DROP COLUMN pricing_version"
    )
    op.execute("DROP TABLE config.pricing")
