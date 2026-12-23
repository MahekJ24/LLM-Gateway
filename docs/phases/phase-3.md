# Phase 3 · Observability and estimated usage

Apply Alembic through 0005_usage. Existing records have unknown prices. Each new attempt snapshots the latest committed version for that model before calling its provider. Add a version with the operator CLI. The two example rates are illustrative USD per million input and output tokens.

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

Run pytest against a migrated isolated PostgreSQL database. Tests cover mid-flight price changes, retries, incomplete estimates, a one-connection pool, revoked keys and application isolation. Monitoring is optional. Reports aggregate retained details on demand. Durable daily rollups, retention maintenance and more explorer filters remain pending. No deletion jobs are enabled.

## Learning topics

Decimal arithmetic, historical pricing, timestamp and ID cursors, histogram quantiles, bounded metric labels and telemetry isolation.
