"""Workspace provider credentials. Null ciphertext is an explicit opt-out."""

import sqlalchemy as sa
from alembic import op

revision = "0013_credentials"
down_revision = "0012_workspaces"


def upgrade() -> None:
    oid = op.get_bind().scalar(
        sa.text("SELECT oid FROM pg_database WHERE datname=current_database()")
    )
    role = f"gateway_console_{int(oid)}"
    op.execute("""CREATE TABLE config.provider_credentials(
        workspace_id text REFERENCES config.workspaces ON DELETE CASCADE,
        provider text CHECK(provider='gemini'),
        ciphertext bytea,
        version bigint NOT NULL DEFAULT 1,
        updated_at timestamptz NOT NULL DEFAULT now(),
        PRIMARY KEY(workspace_id,provider))""")
    op.execute("ALTER TABLE config.provider_credentials ENABLE ROW LEVEL SECURITY")
    op.execute(f"""CREATE POLICY tenant_scope ON config.provider_credentials TO {role}
        USING(workspace_id=nullif(current_setting('gateway.workspace',true),''))""")
    op.execute(f"GRANT SELECT,INSERT,UPDATE ON config.provider_credentials TO {role}")


def downgrade() -> None:
    if op.get_bind().scalar(
        sa.text("SELECT EXISTS(SELECT FROM config.provider_credentials)")
    ):
        raise RuntimeError("Downgrade would discard credential policies")
    op.drop_table("provider_credentials", schema="config")
