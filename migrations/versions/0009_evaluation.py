"""Application-scoped version snapshots and content-free benchmark history."""

from alembic import op

revision = "0009_evaluation"
down_revision = "0008_devices"


def upgrade() -> None:
    for sql in (
        """CREATE TABLE evaluation.datasets(id text PRIMARY KEY, application_id text NOT NULL REFERENCES config.applications,
        name text NOT NULL, version integer NOT NULL CHECK(version>0), body jsonb NOT NULL,
        created_at timestamptz NOT NULL DEFAULT now(),UNIQUE(application_id,name,version))""",
        """CREATE TABLE evaluation.runs(id text PRIMARY KEY,dataset_id text NOT NULL REFERENCES evaluation.datasets,
        models text[] NOT NULL,status text NOT NULL CHECK(status IN ('running','completed','failed','expired')),
        created_at timestamptz NOT NULL DEFAULT now(),finished_at timestamptz)""",
        "CREATE INDEX run_history ON evaluation.runs(dataset_id,created_at DESC)",
        """CREATE TABLE evaluation.results(run_id text REFERENCES evaluation.runs,model_id text NOT NULL REFERENCES config.models,
        case_id text NOT NULL,request_id text UNIQUE NOT NULL,evaluator text NOT NULL,score double precision,
        input_tokens bigint,output_tokens bigint,estimated_usd numeric(40,12),threshold double precision NOT NULL,passed boolean NOT NULL,error text,elapsed_ms double precision NOT NULL,PRIMARY KEY(run_id,model_id,case_id))""",
    ):
        op.execute(sql)


def downgrade() -> None:
    op.execute(
        """DO $$ BEGIN IF EXISTS(SELECT FROM evaluation.datasets) THEN RAISE EXCEPTION 'Evaluation history exists'; END IF; END $$"""
    )
    for table in ("results", "runs", "datasets"):
        op.execute("DROP TABLE evaluation." + table)
