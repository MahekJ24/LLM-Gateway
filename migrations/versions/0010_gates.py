"""Active baseline per dataset and canonical model set. Capture policy at enqueue."""

from alembic import op

revision = "0010_gates"
down_revision = "0009_evaluation"


def upgrade() -> None:
    op.execute("""CREATE TABLE evaluation.baselines(
    dataset_id text REFERENCES evaluation.datasets,models text[] NOT NULL,
    run_id text NOT NULL REFERENCES evaluation.runs,policy jsonb NOT NULL,
    PRIMARY KEY(dataset_id,models))""")
    op.execute("""ALTER TABLE evaluation.runs ADD baseline_id text REFERENCES evaluation.runs,
    ADD gate_policy jsonb, ADD gate jsonb, ADD CHECK((baseline_id IS NULL)=(gate_policy IS NULL))""")


def downgrade() -> None:
    op.execute(
        """DO $$ BEGIN IF EXISTS(SELECT FROM evaluation.baselines) THEN RAISE EXCEPTION 'Gate history exists'; END IF; END $$"""
    )
    op.execute("DROP TABLE evaluation.baselines")
    op.execute(
        "ALTER TABLE evaluation.runs DROP COLUMN baseline_id,DROP COLUMN gate_policy,DROP COLUMN gate"
    )
