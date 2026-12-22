"""Manual model registry, grants and durable content-free history."""

from alembic import op

revision = "0002_gateway"
down_revision = "0001_schemas"


def upgrade() -> None:
    for statement in (
        """CREATE TABLE config.providers (
        id text PRIMARY KEY CHECK(id IN ('mock','ollama','gemini')),
        enabled boolean NOT NULL DEFAULT true)""",
        "INSERT INTO config.providers(id) VALUES ('mock'), ('ollama'), ('gemini')",
        """CREATE TABLE config.models (
        id text PRIMARY KEY, provider text NOT NULL REFERENCES config.providers,
        native text NOT NULL, alias text UNIQUE NOT NULL,
        context_limit integer NOT NULL CHECK(context_limit>0),
        structured boolean NOT NULL, enabled boolean NOT NULL DEFAULT true,
        UNIQUE(provider,native), CHECK(id=provider||'/'||native))""",
        """INSERT INTO config.models(id,provider,native,alias,context_limit,structured)
        VALUES ('mock/echo','mock','echo','demo',8192,true)""",
        """CREATE TABLE config.applications (
        id text PRIMARY KEY, name text NOT NULL UNIQUE,
        policy text NOT NULL CHECK(policy IN ('local_only','flexible','provider_restricted')),
        providers text[] NOT NULL,
        created_at timestamptz NOT NULL DEFAULT now())""",
        """CREATE TABLE config.api_keys (
        key_hash text PRIMARY KEY, application_id text NOT NULL REFERENCES config.applications,
        created_at timestamptz NOT NULL DEFAULT now(), revoked_at timestamptz,
        expires_at timestamptz)""",
        """CREATE TABLE config.api_key_permissions (
        key_hash text REFERENCES config.api_keys, model_id text REFERENCES config.models,
        PRIMARY KEY(key_hash,model_id))""",
        """CREATE TABLE operational.requests (
        id text PRIMARY KEY, application_id text NOT NULL REFERENCES config.applications,
        created_at timestamptz NOT NULL DEFAULT now(), requested_model text NOT NULL,
        model_id text REFERENCES config.models, policy text NOT NULL,
        strategy text NOT NULL DEFAULT 'manual', reason text NOT NULL,
        status integer CHECK(status BETWEEN 100 AND 599), latency_ms double precision,
        input_tokens bigint, output_tokens bigint, finished_at timestamptz)""",
        "CREATE INDEX app_history ON operational.requests(application_id,created_at DESC,id DESC)",
        """CREATE TABLE operational.request_attempts (
        request_id text REFERENCES operational.requests, attempt_number integer CHECK(attempt_number>0),
        model_id text NOT NULL REFERENCES config.models, created_at timestamptz NOT NULL DEFAULT now(),
        finished_at timestamptz, status integer, reason text, latency_ms double precision,
        input_tokens bigint,output_tokens bigint,PRIMARY KEY(request_id,attempt_number))""",
    ):
        op.execute(statement)


def downgrade() -> None:
    # Loss of operational history must never be an automatic recovery step.
    op.execute("""DO $$ BEGIN IF EXISTS (SELECT 1 FROM operational.requests)
        OR EXISTS (SELECT 1 FROM config.applications)
        OR EXISTS (SELECT 1 FROM config.models WHERE id <> 'mock/echo')
        THEN RAISE EXCEPTION 'Refusing downgrade of populated gateway'; END IF; END $$""")
    for table in (
        "operational.request_attempts",
        "operational.requests",
        "config.api_key_permissions",
        "config.api_keys",
        "config.applications",
        "config.models",
        "config.providers",
    ):
        op.execute("DROP TABLE " + table)
