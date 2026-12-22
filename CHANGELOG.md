# Change history

## Unreleased · Phase 1

Added authenticated manual chat with mock, Ollama and Gemini adapters, key grants and revocation, restricted routing, structured output checks, CLI administration and durable history. Checkout now targets Node 24. Live Gemini verification remains pending.

## Unreleased · Phase 0

Added a locked runtime, typed chat contract, local diagnostic page, correlated errors, metrics, PostgreSQL migration, Compose startup and automated tests.


## Unreleased · Documentation 0.4

Use one PostgreSQL database with three logical schemas: `config` for registry, pricing and policy data, `operational` for requests and attempts, and `evaluation` for datasets and results. Each request has zero or more attempts. A blocked transition is a routing event, never a provider call. In Phase 3 store the estimated cost and applicable pricing version per attempt. Preserve historical estimates when rates change.

## Unreleased · Documentation 0.3

Accept aliases and provider-qualified IDs for manual selection and reserve `auto` for rule-based routing. Define JSON Schema mode in Phase 0 and enforce it from Phase 1. Return null for unavailable token counts and add explicitly labelled estimates where feasible in Phase 3. Use FastAPI with /docs, /redoc, /openapi.json, /health/live, /health/ready and /metrics. Restrict operational access appropriately.

## Unreleased · Documentation 0.2

Consolidated approved P1–P6 decisions, same-host privacy rules, fallback permissions, dataset portability and Phase 6 release criteria. Added a delivery roadmap and Phase 0 design proposals. No runtime features released.
