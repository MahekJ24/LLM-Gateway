"""Operator-provisioned owners. Existing applications remain CLI-only."""

from alembic import op

revision = "0007_workspace"
down_revision = "0006_daily"


def upgrade() -> None:
    for sql in (
        """CREATE TABLE config.accounts(id text PRIMARY KEY,email text UNIQUE NOT NULL,
        login_hash text UNIQUE NOT NULL,enabled boolean NOT NULL DEFAULT true)""",
        "CREATE TABLE config.workspaces(id text PRIMARY KEY,name text NOT NULL)",
        """CREATE TABLE config.memberships(account_id text REFERENCES config.accounts,
        workspace_id text REFERENCES config.workspaces,role text NOT NULL CHECK(role IN ('owner','member')),
        PRIMARY KEY(account_id,workspace_id))""",
        """CREATE TABLE config.sessions(token_hash text PRIMARY KEY,account_id text NOT NULL,
        workspace_id text NOT NULL,expires_at timestamptz NOT NULL DEFAULT now()+interval '1 hour',
        FOREIGN KEY(account_id,workspace_id) REFERENCES config.memberships ON DELETE CASCADE)""",
        """CREATE TABLE config.workspace_models(workspace_id text REFERENCES config.workspaces,
        model_id text REFERENCES config.models, PRIMARY KEY(workspace_id,model_id))""",
        """ALTER TABLE config.applications DROP CONSTRAINT applications_name_key,
        ADD workspace_id text REFERENCES config.workspaces,
        ADD description text NOT NULL DEFAULT '',
        ADD environment text NOT NULL DEFAULT 'development' CHECK(environment IN ('development','production')),
        ADD UNIQUE NULLS NOT DISTINCT(workspace_id,name)""",
        """CREATE TABLE config.app_models(application_id text REFERENCES config.applications,
        model_id text REFERENCES config.models,priority integer NOT NULL,
        PRIMARY KEY(application_id,model_id),UNIQUE(application_id,priority))""",
        """ALTER TABLE config.api_keys ADD public_id uuid UNIQUE NOT NULL DEFAULT gen_random_uuid(),
        ADD label text NOT NULL DEFAULT 'CLI', ADD temporary boolean NOT NULL DEFAULT false""",
    ):
        op.execute(sql)


def downgrade() -> None:
    op.execute("""DO $$ BEGIN IF EXISTS(SELECT 1 FROM config.workspaces)
        THEN RAISE EXCEPTION 'Refusing to discard workspace ownership'; END IF; END $$""")
    op.execute(
        "ALTER TABLE config.api_keys DROP COLUMN public_id,DROP COLUMN label,DROP COLUMN temporary"
    )
    op.execute("DROP TABLE config.app_models")
    op.execute("""ALTER TABLE config.applications DROP COLUMN workspace_id,DROP COLUMN description,
        DROP COLUMN environment,ADD UNIQUE(name)""")
    for table in (
        "workspace_models",
        "sessions",
        "memberships",
        "workspaces",
        "accounts",
    ):
        op.execute("DROP TABLE config." + table)
