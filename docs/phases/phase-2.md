# Phase 2 · Ordered routing and fallback

Apply migrations through 0004_rules before serving traffic. Existing keys remain manual with no configured alternatives. Issue a fresh key to configure ordered routes. Keep generated keys out of logs.

```sh
KEY=$(docker compose exec -T api python -m llm_gateway.cli issue "routing-$(openssl rand -hex 6)" demo --automatic)
curl -sS http://localhost:3000/v1/chat/completions \
  -H "Authorization: Bearer $KEY" -H 'Content-Type: application/json' \
  -d '{"model":"auto","messages":[{"role":"user","content":"hello"}]}'
```

List registered model aliases in priority order after the application name. The example has a single local mock. For an application with multiple providers, use --cross-provider only when transitions are authorized. The default local_only policy still excludes Gemini. To grant a restricted list use --policy provider_restricted and repeat --provider for each permitted provider.

The first eligible model wins for auto. Manual selection requires a permitted primary and routing.allow_fallback=true for substitution. Setting allow_fallback=false disables substitution. Provider allowlists intersect. A fallback rechecks the grant, model availability, context and structured output capability. Timeouts, rate limits and unavailable providers can trigger a switch within a shared inference deadline (90 seconds by default). Exhaustion returns no_permitted_fallback. History stores strategy and blocked model IDs with reasons. Each dispatch has a separate attempt row. Losing an accounting write never triggers another inference.

## Live verification

A synthetic FastAPI request to gemini-3.1-flash-lite returned the correct arithmetic answer and a persisted 200. The temporary gateway credential was revoked. A listed 2.5 Flash-Lite model returned 404 during generation. Confirm model availability with a real request before relying on it.

The host process supports GEMINI_USE_ENV_PROXY=true with a trusted HTTPS_PROXY and system CA store when direct egress is unavailable. This is off by default and scoped to the Gemini hostname. Local Ollama bypasses the proxy. The cloud demo container is separate from this host verification.

## Reliability controls

Set these in the ignored .env and recreate the API service. Values apply across applications.

| Setting | Default | Meaning |
| --- | --- | --- |
| MAX_RETRIES | 0 | Extra calls per model, from 0 through 3 |
| ATTEMPT_TIMEOUT | 90 | Seconds per dispatch, greater than zero through 300 |
| REQUEST_TIMEOUT | 90 | Shared inference budget in seconds, greater than zero through 300 |

Retries can duplicate work after an upstream timeout. Enable them only if that risk is acceptable. The gateway rechecks credentials and policy after waiting. Provider requests and waits run outside database transactions. Database accounting can extend HTTP latency beyond the inference budget.

Transient timeouts, 429 and 503 use exponential backoff starting at 250 ms. Retry-After accepts seconds or HTTP dates. A delay beyond the remaining budget rules out a retry. The worker remembers provider guidance for up to one day. HTTP 400, credential errors, invalid responses and schema failures stop immediately. Disabling fallback prevents substitution. Same-model retries have their own setting.

Three transient failures open a provider circuit for 30 seconds. One probe may run after cooldown. Failure reopens the circuit and successful recovery clears it. Each API worker keeps its own state in memory. Restarting a worker resets its state. Inspect gateway_provider_blocked on /metrics or inspect request attempts in PostgreSQL. A blocked circuit creates no provider attempt.

## Task and cost rules

Register a model with repeated --task flags to require an exact routing.task match. Untagged models accept all tasks. Use --cost-micros on register for the estimated cost of one dispatch in millionths of a US dollar. Use --max-cost-micros on issue to exclude more expensive models and models without an estimate. The built-in mock has a zero estimate. Costs are static operator estimates. Total spend tracking and historical estimates belong to Phase 3.

## Reproduce recovery

Run the following with TEST_DATABASE_URL pointing at a disposable migrated database.

```sh
uv run pytest -v tests/test_reliability_http.py tests/test_reliability.py tests/test_rules.py
```

The test-only scripted HTTP transport drives the real adapter and accounting path. A 503 followed by a 200 creates two ordered attempts for one request. Other cases include quota errors, deadline cancellation, revocation during backoff and circuit rejection. Production requests cannot enable fault injection.

## Learning topics

Circuit breakers, exponential backoff, HTTP-date parsing, provider isolation, authorization revalidation, per-attempt accounting and concurrency control.
