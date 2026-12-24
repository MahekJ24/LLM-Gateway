"""Tenant-aware console role, invitation lifecycle and ownership defaults."""

import sqlalchemy as sa
from alembic import op

revision = "0012_workspaces"
down_revision = "0011_identity"

WS = "nullif(current_setting('gateway.workspace',true),'')"
APP = "application_id IN (SELECT id FROM config.applications)"
DEVICE = "device_id IN (SELECT id FROM config.devices)"
DATASET = "dataset_id IN (SELECT id FROM evaluation.datasets)"
RULES = {
    "config.workspaces": ("SELECT,UPDATE", f"id={WS}"),
    "config.applications": ("SELECT,INSERT,UPDATE", f"workspace_id={WS}"),
    "config.workspace_models": ("SELECT,INSERT", f"workspace_id={WS}"),
    "config.devices": ("SELECT,INSERT,UPDATE", f"workspace_id={WS}"),
    "config.models": ("SELECT,INSERT,UPDATE", f"device_id IS NULL OR {DEVICE}"),
    "config.api_keys": ("SELECT,INSERT,UPDATE,DELETE", APP),
    "config.api_key_permissions": (
        "SELECT,INSERT,DELETE",
        "key_hash IN (SELECT key_hash FROM config.api_keys)",
    ),
    "config.app_models": ("SELECT,INSERT,DELETE", APP),
    "operational.requests": ("SELECT", APP),
    "operational.request_attempts": (
        "SELECT",
        "request_id IN (SELECT id FROM operational.requests)",
    ),
    "operational.device_events": ("INSERT", DEVICE),
    "evaluation.datasets": ("SELECT,INSERT", APP),
    "evaluation.runs": ("SELECT,INSERT", DATASET),
    "evaluation.results": ("SELECT", "run_id IN (SELECT id FROM evaluation.runs)"),
    "evaluation.baselines": ("SELECT,INSERT,UPDATE", DATASET),
}


def db_role() -> str:
    oid = op.get_bind().scalar(
        sa.text("SELECT oid FROM pg_database WHERE datname=current_database()")
    )
    return f"gateway_console_{int(oid)}"


def upgrade() -> None:
    role = db_role()
    for sql in (
        """ALTER TABLE config.memberships DROP CONSTRAINT memberships_role_check,
        ADD CONSTRAINT memberships_role_check CHECK(role IN ('owner','admin','developer','viewer','member'))""",
        """ALTER TABLE config.workspaces ADD template text NOT NULL DEFAULT 'personal',
        ADD template_version integer NOT NULL DEFAULT 1""",
        "ALTER TABLE config.devices ADD issued_by text REFERENCES config.accounts",
        "ALTER TABLE config.api_keys ADD issued_by text REFERENCES config.accounts",
        """CREATE TABLE config.invitations(id text PRIMARY KEY,workspace_id text REFERENCES config.workspaces NOT NULL,
        email text NOT NULL,role text NOT NULL CHECK(role IN ('viewer','developer','admin')),
        code_hash text UNIQUE NOT NULL,inviter text NOT NULL REFERENCES config.accounts,
        expires_at timestamptz NOT NULL DEFAULT now()+interval '24 hours', UNIQUE(workspace_id,email))""",
        f"CREATE ROLE {role} NOLOGIN NOINHERIT NOBYPASSRLS",
        f"GRANT {role} TO CURRENT_USER",
        f"GRANT USAGE ON SCHEMA config, operational, evaluation TO {role}",
        f"GRANT SELECT ON config.providers TO {role}",
    ):
        op.execute(sql)
    for table, (rights, expr) in RULES.items():
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        check = DEVICE if table == "config.models" else expr
        op.execute(
            f"CREATE POLICY tenant_scope ON {table} TO {role} USING ({expr}) WITH CHECK ({check})"
        )
        op.execute(f"GRANT {rights} ON {table} TO {role}")


def downgrade() -> None:
    role = db_role()
    op.execute("""DO $$ BEGIN IF EXISTS(SELECT FROM config.invitations) OR EXISTS(SELECT FROM config.memberships
    WHERE role NOT IN ('owner','member') GROUP BY account_id) OR EXISTS(SELECT FROM config.memberships GROUP BY account_id HAVING count(*)>1)
    OR EXISTS(SELECT FROM config.api_keys WHERE issued_by IS NOT NULL) THEN RAISE EXCEPTION 'Workspace data exists'; END IF; END $$""")
    for table in RULES:
        op.execute(f"DROP POLICY tenant_scope ON {table}")
        op.execute(f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY")
        op.execute(f"REVOKE ALL ON {table} FROM {role}")
    op.execute(f"REVOKE SELECT ON config.providers FROM {role}")
    op.execute(f"REVOKE USAGE ON SCHEMA config, operational, evaluation FROM {role}")
    op.execute(f"DROP ROLE {role}")
    op.execute("DROP TABLE config.invitations")
    op.execute("ALTER TABLE config.devices DROP COLUMN issued_by")
    op.execute("ALTER TABLE config.api_keys DROP COLUMN issued_by")
    op.execute(
        "ALTER TABLE config.workspaces DROP COLUMN template,DROP COLUMN template_version"
    )
    op.execute(
        "ALTER TABLE config.memberships DROP CONSTRAINT memberships_role_check, ADD CONSTRAINT memberships_role_check CHECK(role IN ('owner','member'))"
    )
