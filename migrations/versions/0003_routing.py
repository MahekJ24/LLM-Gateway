"""Opt-in ordered routing and content-free denial records."""

from alembic import op

revision = "0003_routing"
down_revision = "0002_gateway"


def upgrade() -> None:
    op.execute("""ALTER TABLE config.applications
    ADD automatic boolean NOT NULL DEFAULT false,
    ADD cross_provider boolean NOT NULL DEFAULT false""")
    op.execute("ALTER TABLE config.api_key_permissions ADD priority integer")
    op.execute(
        "ALTER TABLE operational.requests ADD blocked text[] NOT NULL DEFAULT '{}'"
    )


def downgrade() -> None:
    op.execute("""DO $$ BEGIN IF EXISTS (SELECT 1 FROM config.applications WHERE automatic OR cross_provider)
    OR EXISTS (SELECT 1 FROM operational.requests WHERE cardinality(blocked)>0)
    OR EXISTS (SELECT 1 FROM config.api_key_permissions WHERE priority IS NOT NULL)
    THEN RAISE EXCEPTION 'Refusing to discard routing configuration'; END IF; END $$""")
    op.execute("ALTER TABLE operational.requests DROP COLUMN blocked")
    op.execute("ALTER TABLE config.api_key_permissions DROP COLUMN priority")
    op.execute(
        "ALTER TABLE config.applications DROP COLUMN automatic,DROP COLUMN cross_provider"
    )
