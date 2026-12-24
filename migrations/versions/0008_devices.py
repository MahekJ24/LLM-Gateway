"""Device registration, grants and content-free events."""

from alembic import op

revision = "0008_devices"
down_revision = "0007_workspace"


def upgrade() -> None:
    for sql in (
        """CREATE TABLE config.devices(id text PRIMARY KEY, workspace_id text NOT NULL REFERENCES config.workspaces,
        name text NOT NULL, pairing_hash text UNIQUE, expires_at timestamptz NOT NULL DEFAULT now()+interval '5 minutes',
        token_hash text UNIQUE, revoked boolean NOT NULL DEFAULT false)""",
        "CREATE INDEX device_workspace ON config.devices(workspace_id)",
        """ALTER TABLE config.models ADD device_id text REFERENCES config.devices, ADD device_model text,
        ADD UNIQUE(device_id,device_model), ADD CHECK((device_id IS NULL)=(device_model IS NULL))""",
        "ALTER TABLE operational.request_attempts ADD device_id text REFERENCES config.devices",
        "CREATE INDEX device_usage ON operational.request_attempts(device_id,created_at DESC) WHERE device_id IS NOT NULL",
        """CREATE TABLE operational.device_events(device_id text REFERENCES config.devices,
        event text NOT NULL, created_at timestamptz NOT NULL DEFAULT now())""",
        "CREATE INDEX device_history ON operational.device_events(device_id, created_at DESC)",
    ):
        op.execute(sql)


def downgrade() -> None:
    op.execute(
        """DO $$ BEGIN IF EXISTS(SELECT FROM config.devices) THEN RAISE EXCEPTION 'Devices exist'; END IF; END $$"""
    )
    op.execute("DROP TABLE operational.device_events")
    op.execute("ALTER TABLE operational.request_attempts DROP COLUMN device_id")
    op.execute(
        "ALTER TABLE config.models DROP COLUMN device_id,DROP COLUMN device_model"
    )
    op.execute("DROP TABLE config.devices")
