"""Workspace audit trail with a 90 day retention floor."""

import sqlalchemy as sa
from alembic import op

revision = "0017_logs"
down_revision = "0016_budgets"


def upgrade() -> None:
    oid = op.get_bind().scalar(
        sa.text("SELECT oid FROM pg_database WHERE datname=current_database()")
    )
    role = f"gateway_console_{int(oid)}"
    op.execute("""CREATE TABLE operational.audit_events(
 id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
 workspace_id text NOT NULL,actor_id text NOT NULL,actor_role text NOT NULL,
 category text NOT NULL CHECK(category IN ('security','audit','operations','finance')),
 action text NOT NULL,request_id text NOT NULL,target_id text)""")
    op.execute(
        "CREATE INDEX audit_pages ON operational.audit_events(workspace_id,category,id DESC)"
    )
    op.execute("CREATE INDEX audit_age ON operational.audit_events(created_at)")
    op.execute("ALTER TABLE operational.audit_events ENABLE ROW LEVEL SECURITY")
    op.execute(f"""CREATE POLICY tenant_scope ON operational.audit_events TO {role}
 USING(workspace_id=nullif(current_setting('gateway.workspace',true),''))""")
    op.execute(f"GRANT SELECT,INSERT ON operational.audit_events TO {role}")
    op.execute("""CREATE FUNCTION operational.protect_events() RETURNS trigger LANGUAGE plpgsql AS $$
 BEGIN
 IF TG_OP='DELETE' AND OLD.created_at < clock_timestamp()-interval '90 days'
 AND current_setting('gateway.retention',true)='apply' THEN RETURN OLD; END IF;
 RAISE EXCEPTION 'Append-only audit trail';
 END $$""")
    op.execute(
        "CREATE TRIGGER protect_events BEFORE UPDATE OR DELETE ON operational.audit_events FOR EACH ROW EXECUTE FUNCTION operational.protect_events()"
    )
    op.execute(
        "CREATE TRIGGER protect_truncate BEFORE TRUNCATE ON operational.audit_events FOR EACH STATEMENT EXECUTE FUNCTION operational.protect_events()"
    )


def downgrade() -> None:
    if op.get_bind().scalar(
        sa.text("SELECT EXISTS(SELECT FROM operational.audit_events)")
    ):
        raise RuntimeError("Refusing to discard audit history")
    op.execute("DROP TABLE operational.audit_events")
    op.execute("DROP FUNCTION operational.protect_events()")
