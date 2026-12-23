"""Daily aggregates contain no request identifiers or conversation content."""

from alembic import op

revision = "0006_daily"
down_revision = "0005_usage"


def upgrade() -> None:
    op.execute("""CREATE TABLE operational.daily (
        application_id text REFERENCES config.applications, bucket date,
        totals jsonb NOT NULL, remaining jsonb, sealed boolean NOT NULL DEFAULT false,
        PRIMARY KEY(application_id,bucket))""")
    op.execute("""CREATE VIEW operational.detail_days AS
    SELECT application_id,(created_at AT TIME ZONE 'UTC')::date AS bucket,
        count(*) AS requests,count(*) FILTER(WHERE status>=400) AS failed_requests,
        count(*) FILTER(WHERE finished_at IS NULL) AS pending_requests,
        sum(latency_ms::numeric) AS request_latency_sum_ms,count(latency_ms) AS request_latency_count
    FROM operational.requests GROUP BY 1,2""")
    op.execute("""CREATE VIEW operational.detail_models AS
    SELECT r.application_id,(r.created_at AT TIME ZONE 'UTC')::date AS bucket,a.model_id,
        count(*) AS attempts,count(distinct a.request_id) AS requests,
        count(*) FILTER(WHERE a.status>=400) AS failed_attempts,
        count(*) FILTER(WHERE a.finished_at IS NULL) AS pending_attempts,
        sum(a.input_tokens) AS known_input_tokens,sum(a.output_tokens) AS known_output_tokens,
        count(*)-count(a.input_tokens) AS unknown_inputs,count(*)-count(a.output_tokens) AS unknown_outputs,
        count(*)-count(a.estimated_usd) AS unknown_costs,sum(a.estimated_usd) AS known_usd,
        array_agg(DISTINCT pricing_version ORDER BY pricing_version) AS pricing_versions,
        sum(a.latency_ms::numeric) AS latency_sum_ms,count(a.latency_ms) AS latency_count,
        percentile_cont(0.5) WITHIN GROUP(ORDER BY a.latency_ms) AS median_ms,
        percentile_cont(0.95) WITHIN GROUP(ORDER BY a.latency_ms) AS p95_ms,
        percentile_cont(0.99) WITHIN GROUP(ORDER BY a.latency_ms) AS p99_ms
        FROM operational.requests r JOIN operational.request_attempts a ON a.request_id=r.id
        GROUP BY 1,2,3""")
    op.execute("""CREATE VIEW operational.day_snapshots AS
        SELECT d.application_id,d.bucket,
        (to_jsonb(d)-'application_id'-'bucket') || jsonb_build_object(
          'currency','USD','models',coalesce(m.models,'[]'::jsonb),
          'attempts',coalesce(m.attempts,0),'unknown_costs',coalesce(m.unknown_costs,0),
          'known_usd',m.known_usd::text,'estimated_usd',CASE WHEN m.unknown_costs=0 THEN m.known_usd::text END
        ) AS totals, d.pending_requests=0 AND coalesce(m.pending,0)=0 AS complete
        FROM operational.detail_days d LEFT JOIN (
          SELECT application_id,bucket,sum(attempts) attempts,sum(pending_attempts) pending,
          sum(unknown_costs) unknown_costs,sum(known_usd) known_usd,
          jsonb_agg(to_jsonb(v)-'application_id'-'bucket' ORDER BY model_id) models
          FROM operational.detail_models v GROUP BY 1,2
        ) m USING(application_id,bucket)""")


def downgrade() -> None:
    op.execute("""DO $$ BEGIN IF EXISTS (SELECT 1 FROM operational.daily)
        THEN RAISE EXCEPTION 'Refusing to discard daily history'; END IF; END $$""")
    for view in ("day_snapshots", "detail_models", "detail_days"):
        op.execute("DROP VIEW operational." + view)
    op.execute("DROP TABLE operational.daily")
