"""Durable spend controls, independent of request-history retention."""

import sqlalchemy as sa
from alembic import op

revision = "0016_budgets"
down_revision = "0015_traffic"
TABLES = (
    "config.budgets",
    "operational.budget_balances",
    "operational.budget_reservations",
)


def upgrade() -> None:
    op.execute("""CREATE TABLE config.budgets(
        workspace_id text REFERENCES config.workspaces, scope text,
        mode text NOT NULL CHECK(mode IN ('disabled','hard','soft','hybrid')),
        limit_usd numeric(40,12) NOT NULL CHECK(limit_usd>=0 AND (limit_usd>0 OR mode='disabled')),
        thresholds integer[] NOT NULL,
        PRIMARY KEY(workspace_id,scope))""")
    op.execute("""CREATE TABLE operational.budget_balances(
        workspace_id text, scope text, period date,
        spent numeric(40,12) NOT NULL DEFAULT 0 CHECK(spent>=0),
        held numeric(40,12) NOT NULL DEFAULT 0 CHECK(held>=0),
        unknown integer NOT NULL DEFAULT 0 CHECK(unknown>=0),
        alerts integer[] NOT NULL DEFAULT '{}',
        PRIMARY KEY(workspace_id,scope,period),
        FOREIGN KEY(workspace_id,scope) REFERENCES config.budgets)""")
    op.execute("""CREATE TABLE operational.budget_reservations(
        id text PRIMARY KEY, workspace_id text NOT NULL REFERENCES config.workspaces,
        application_id text NOT NULL, scopes text[] NOT NULL, period date NOT NULL,
        request_id text NOT NULL, attempt_number integer NOT NULL,
        created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
        model_id text NOT NULL, pricing_version bigint,
        amount numeric(40,12) CHECK(amount>=0), actual numeric(40,12) CHECK(actual>=0),
        state text NOT NULL DEFAULT 'held' CHECK(state IN ('held','uncertain','settled','reconciled')),
        resolved_by text, finished_at timestamptz,
        UNIQUE(request_id,attempt_number),
        FOREIGN KEY(model_id,pricing_version) REFERENCES config.pricing(model_id,version))""")
    op.execute("""CREATE INDEX budget_pending ON operational.budget_reservations(workspace_id,created_at)
    WHERE state IN ('held','uncertain')""")
    oid = op.get_bind().scalar(
        sa.text("SELECT oid FROM pg_database WHERE datname=current_database()")
    )
    role = f"gateway_console_{int(oid)}"
    for table in TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"""CREATE POLICY tenant_scope ON {table} TO {role}
            USING(workspace_id=nullif(current_setting('gateway.workspace',true),''))""")
        grants = (
            "SELECT,INSERT,UPDATE" if table == "config.budgets" else "SELECT,UPDATE"
        )
        op.execute(f"GRANT {grants} ON {table} TO {role}")


def downgrade() -> None:
    if op.get_bind().scalar(sa.text("SELECT EXISTS(SELECT FROM config.budgets)")):
        raise RuntimeError("Refusing to discard budget data")
    for table in reversed(TABLES):
        op.execute("DROP TABLE " + table)
