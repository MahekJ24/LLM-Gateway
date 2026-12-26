"""Traffic settings survive restarts and key rotation."""

import sqlalchemy as sa
from alembic import op

revision = "0015_traffic"
down_revision = "0014_keys"
TABLES = ("workspaces", "applications", "api_keys")


def upgrade() -> None:
    for table in TABLES:
        op.execute(
            "ALTER TABLE config."
            + table
            + " ADD traffic jsonb NOT NULL DEFAULT '{}'::jsonb"
        )


def downgrade() -> None:
    for table in TABLES:
        if op.get_bind().scalar(
            sa.text(
                "SELECT EXISTS(SELECT FROM config."
                + table
                + " WHERE traffic <> '{}'::jsonb)"
            )
        ):
            raise RuntimeError("Clear traffic policies before downgrade")
        op.execute("ALTER TABLE config." + table + " DROP traffic")
