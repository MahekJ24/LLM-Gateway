# Phase 3 · Observability and estimated usage

Apply Alembic through 0006_daily. Existing records have unknown prices. Each new attempt snapshots the latest committed version for that model before calling its provider. Add a version with the operator CLI. The two example rates are illustrative USD per million input and output tokens.

```sh
docker compose exec -T api python -m llm_gateway.cli price ollama/example 1.000001 2
```

Use a registered canonical ID. Pricing uses decimal arithmetic with six fractional digits for rates and twelve for USD results. The Phase 2 preflight cost ceiling continues to use the model's flat estimate. Provider bills, cache discounts, tiered pricing and extra token dimensions are outside this calculation.

## Reports

Use an existing application bearer key with either endpoint in Swagger. The API validates the grant on each page. Reports include only the associated application. Use trusted clients and avoid sharing keys or command histories.

- GET /v1/requests?limit=20 returns the newest records with all attempts in dispatch order. Pass next_cursor as a URL-encoded cursor parameter for the next page. Limits range from 1 through 100.
- GET /v1/usage?period=day or period=month groups attempts by model and UTC period. Requests are distinct within each group. A fallback spanning two models counts in each group. Do not add these request counts to find unique traffic. Latency percentiles refer to attempts in milliseconds.

Unknown usage or rates leave estimated_usd null. known_usd is the sum of priced attempts only. unknown_costs counts incomplete attempts. Estimated USD amounts use decimal strings. A blocked request has zero attempts. Mock echo reports no usage.

## Local monitoring

Set a unique GRAFANA_PASSWORD in your ignored .env before the first startup. Grafana persists its initial account in a volume. Keep the gateway and aggregate metrics on a trusted network. The metrics path is unauthenticated and intentionally omits keys, application IDs, prompts and model aliases.

```sh
docker compose -f compose.yaml -f compose.monitoring.yaml up -d --build
```

Open http://127.0.0.1:3001/d/gateway-ops with the local admin account. Prometheus scrapes api:8000 every ten seconds and retains seven days. Check http://127.0.0.1:9090/targets for scrape status. Rate panels need two samples and real traffic. Missing samples do not imply zero usage. Counters reset on process restart. PostgreSQL reports are authoritative for estimates.

## Verification and remaining work

Run pytest against a migrated isolated PostgreSQL database. Tests cover mid-flight price changes, retries, incomplete estimates, a one-connection pool, revoked keys and application isolation. Monitoring is optional. No deletion jobs are scheduled. Use the commands below for manual maintenance.

## Learning topics

Decimal arithmetic, historical pricing, timestamp and ID cursors, histogram quantiles, bounded metric labels and telemetry isolation.

## Daily reporting and filters

GET /v1/usage/daily counts each logical request once and lists its application's total attempts, including retries, for that day. Policy denials contribute to request counts without creating provider attempts. Use GET /v1/usage?period=day or month for a per-model breakdown. All attempts now belong to the UTC day of the original request. This differs from the initial Phase 3 grouping for calls spanning midnight.

GET /v1/requests accepts status, model and provider together with limit and cursor. Filters apply to the final request row. For example, use /v1/requests?status=200&provider=mock&model=mock%2Fecho. Repeat all filters when following the cursor. A failed first provider followed by a successful fallback appears under the final selected provider. Inspect attempts for the original failure.

## Safe maintenance

The following commands preview changes. Scope a job to one application with --application-id ID. Omit that option to inspect all applications.

```sh
docker compose exec -T api python -m llm_gateway.cli rollup
docker compose exec -T api python -m llm_gateway.cli cleanup --limit 100
docker compose exec -T api python -m llm_gateway.cli expire --limit 100
```

Only append --apply to commit a reviewed operation. Cleanup and expiry permanently remove data. Back up the database first. There is no automatic scheduler.

1. Rollup recomputes completed UTC days before today. Each snapshot separates logical requests from provider attempts and preserves failure counts, latency sums, usage, pricing version IDs and estimated USD. A day with unfinished work is skipped.
2. Cleanup selects at most 1–1000 requests per run from days strictly older than the 30-day cutoff. It compares saved totals to current details before deletion. Each batch uses REPEATABLE READ. If PostgreSQL reports a serialization conflict, the transaction rolls back. Preview the batch again before retrying. The first batch seals the original summary. Later batches compare remaining details with a separate checkpoint. A mismatch blocks the day. Never regenerate sealed totals from partial data.
3. Expire removes at most 1–1000 sealed daily summaries per run strictly beyond the 365-day cutoff, only after all associated details are gone. Pricing versions remain available. Evaluation data is outside these jobs.

Unsealed reports read current details. Sealed reports read the complete snapshot even during partial cleanup. Daily percentiles remain available. Multi-day monthly groups that include purged details return null for median, P95 and P99 because merging daily percentiles would be inaccurate. Weighted mean latency and accounting totals remain available. Request history stops showing details as batches are deleted.
