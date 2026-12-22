# Phase 1 · Core gateway verification

**In progress.** Live Gemini verification is outstanding. Keep Phase 2 and management UI work separate. No merges to main were performed.

## Delivered

Manual aliases and qualified names, application keys and per-model grants, local and hosted privacy restrictions, async adapters, deterministic text and structured mock output, sanitized HTTP errors, durable request and attempt records, and operator commands. The service dashboard remains diagnostic only.

## Evidence

- [Phase 0 checkout fix](https://github.com/MahekJ24/LLM-Gateway/actions/runs/50814868535) passed with actions/checkout@v6 and no Node 20 deprecation warning.
- [Phase 1 CI](https://github.com/MahekJ24/LLM-Gateway/actions/runs/51066128882) passed on the implementation commit. Ruff, mypy, PostgreSQL tests and a clean Compose startup were checked.
- The auditor ran failing tests before each new component. Defects included ambiguous policy overrides, cloud-tagged model IDs, retryability of missing provider credentials and recording the original policy after narrowing. Regression coverage verifies zero unauthorized dispatch, transaction rollback, cancellation, atomic key provisioning, app isolation and no repeated inference after accounting failure.
- The final independent run passed 76 tests including live Ollama. The live Gemini test was skipped. Ordinary offline runs passed 75 with both live tests skipped.
- Migration 0002_gateway was applied, reversed on an empty test registry and reapplied. Downgrade refuses a populated application registry or request history.
- A real local Qwen 2.5 0.5B call via Ollama returned a normalized answer with 37 input and 12 output tokens. A separate structured request passed JSON validation. These were host-process tests on Linux. No Mac performance claim is implied.
- The updated Docker deployment returned readiness 200 and a mock completion 200, persisted the request, then returned 401 after key revocation. The live OpenAPI document passed specification validation.

## Limits

Hosted Gemini tests use intercepted HTTP responses until credentials are available. The deployed preview has no hosted credentials. A local-only deployment trusts the local Ollama process and its installed weights. The context preflight is an estimate. Usage can be unknown. No automatic routing, provider failover or automatic retries of inference are active. CLI history shows the most recent 20 records. Full historical browsing belongs to Phase 3.

## Learning topics

Bearer key lifecycle, fail-closed authorization, SQL transaction scope, ASGI test transports, adapter normalization, structured output validation and idempotent reconciliation.
