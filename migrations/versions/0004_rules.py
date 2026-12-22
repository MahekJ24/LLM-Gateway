"""Operator-supplied per-dispatch estimates in millionths of a US dollar."""

from alembic import op

revision = "0004_rules"
down_revision = "0003_routing"


def upgrade() -> None:
    op.execute("""ALTER TABLE config.models ADD tasks text[] NOT NULL DEFAULT '{}',
        ADD cost_micros bigint CHECK(cost_micros>=0)""")
    op.execute("UPDATE config.models SET cost_micros=0 WHERE provider='mock'")
    op.execute(
        "ALTER TABLE config.applications ADD max_cost_micros bigint CHECK(max_cost_micros>=0)"
    )


def downgrade() -> None:
    op.execute("""DO $$ BEGIN IF EXISTS (SELECT 1 FROM config.models WHERE cardinality(tasks)>0
    OR (provider<>'mock' AND cost_micros IS NOT NULL))
    OR EXISTS (SELECT 1 FROM config.applications WHERE max_cost_micros IS NOT NULL)
    THEN RAISE EXCEPTION 'Refusing to discard routing rules'; END IF; END $$""")
    op.execute("ALTER TABLE config.models DROP COLUMN tasks,DROP COLUMN cost_micros")
    op.execute("ALTER TABLE config.applications DROP COLUMN max_cost_micros")
