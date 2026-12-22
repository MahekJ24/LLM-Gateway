# Phase 2 · Ordered routing and fallback

The first increment adds deterministic selection. Apply migration 0003_routing before serving traffic. Existing keys remain manual with no configured alternatives. Issue a fresh key to configure ordered routes. Keep generated keys out of logs.

```sh
KEY=$(docker compose exec -T api python -m llm_gateway.cli issue "routing-$(openssl rand -hex 6)" demo --automatic)
curl -sS http://localhost:3000/v1/chat/completions \
  -H "Authorization: Bearer $KEY" -H 'Content-Type: application/json' \
  -d '{"model":"auto","messages":[{"role":"user","content":"hello"}]}'
```

List registered model aliases in priority order after the application name. The example has a single local mock. For an application with multiple providers, use --cross-provider only when transitions are authorized. The default local_only policy still excludes Gemini. To grant a restricted list use --policy provider_restricted and repeat --provider for each permitted provider.

The first eligible model wins for auto. Manual selection requires a permitted primary and routing.allow_fallback=true for substitution. Setting allow_fallback=false disables substitution. Provider allowlists intersect. A fallback rechecks the grant, model availability, context and structured output capability. Timeouts, rate limits and unavailable providers can trigger a switch within a shared 90-second inference deadline. Exhaustion returns no_permitted_fallback. History stores strategy and blocked model IDs with reasons. Each dispatch has a separate attempt row. Losing an accounting write never triggers another inference.

## Verification and remaining work

A synthetic FastAPI request to gemini-3.1-flash-lite returned the correct arithmetic answer and a persisted 200. The temporary gateway credential was revoked. A listed 2.5 Flash-Lite model returned 404 during generation. Confirm model availability with a real request before relying on it.

The host process supports GEMINI_USE_ENV_PROXY=true with a trusted HTTPS_PROXY and system CA store when direct egress is unavailable. This is off by default and scoped to the Gemini hostname. Local Ollama bypasses the proxy. The cloud demo container is separate from this host verification.

Next implement task and cost rules, health-aware ordering, bounded retries with Retry-After, circuit breakers and scripted fault simulation. No same-model retries in this increment.

## Learning topics

Policy intersection, transport isolation, transaction boundaries, authorization revalidation and per-attempt accounting.
