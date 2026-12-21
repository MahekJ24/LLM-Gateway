# AI_CONTEXT.md: LLM Gateway

Audience: the AI coding agent working in this repository.
Owner: Mahek. Version 0.4, 2026-12-15. This is a living file: update it in the same commit as any change that makes it inaccurate.

Read this file completely at the start of every session. Then read the files it points to before touching code.

---

## 1. What you are building

LLM Gateway is a self-hosted infrastructure platform. Applications call one API; the platform routes each request to an LLM provider (Gemini, Ollama, or a deterministic mock), handles failures, records telemetry and cost, and lets the owner benchmark models against datasets. A CI gate fails builds when evaluation results regress.

It is a standalone portfolio project, built deliberately and in phases. It is judged on engineering quality (reliability, testability, documentation, reproducibility), not on feature count.

Core proposition: one platform to connect, operate, evaluate and observe multiple AI models.

## 2. Sources of truth

| Topic | Where |
|---|---|
| Product scope, specs, roadmap, acceptance criteria | `docs/MASTER_SPEC.md` (the owner's master document, exported into the repo) |
| Standing rules and conventions for you | this file |
| Architectural decisions and reasoning | `docs/adr/` (one file per decision) |
| Setup, usage, troubleshooting | `README.md` and `docs/` |

If `docs/MASTER_SPEC.md` is missing, stop and ask the owner for it. Do not reconstruct the spec from this file alone. If two sources conflict, say so and ask; do not pick silently.

## 3. How the owner works (follow these)

- **Evidence over assumption.** No speculative complexity. Every architectural decision needs documented reasoning (an ADR).
- **Fail loud.** Errors are explicit and traceable. Never swallow an exception, never return a default that hides a failure.
- **Single responsibility.** Each component does one thing cleanly.
- **Corrections are authoritative.** When the owner corrects you, treat it as ground truth and apply it fully across the codebase and docs, not just at the one spot mentioned.
- **Living documentation.** Docs are versioned, first-class assets. Code and docs change together.

## 4. Hard rules

1. No fake implementations. Do not stub a feature so it looks complete. A feature is either working and tested or explicitly marked not started.
2. Do not mark anything complete without running its tests and observing the real result.
3. Never invent test results, command output, or benchmark numbers. If you could not run something, say so.
4. If a live provider cannot be reached, distinguish an environment failure from an implementation failure in your report.
5. Do not overwrite working code you have not read and understood.
6. Provider-specific logic stays inside that provider's adapter. The routing engine contains no provider API logic.
7. No technology outside section 6 without an ADR approved by the owner. Specifically, do not introduce Celery, Redis, Kubernetes, Terraform, or other distributed infrastructure without a demonstrated, documented requirement.
8. Never put API keys, provider credentials, or prompt/response content in logs, metrics, dashboards, commits, or test fixtures. Never store raw provider credentials in plaintext in the database.
9. Every dashboard element or reported metric reflects real data, or is visibly labelled as demonstration data. No fake metrics.
10. All costs are labelled estimates unless verified billing data exists.
11. Do not silently switch models in a way that violates an application's stated requirements.

## 5. Working method

### 5.1 Phase workflow

Work one phase at a time, in the order in section 9. For each phase:

1. Inspect the repository and current state first.
2. Write a short phase plan: intended implementation, files and modules involved, risks, and any ADRs needed. Commit it under `docs/phases/`.
3. Implement.
4. Run the relevant tests. Fix failures. Run the full suite before closing the phase.
5. Update documentation (this file, README, ADRs, API docs, changelog).
6. Write a phase report: what was done, test evidence, remaining limitations, and decisions that need the owner.
7. **Stop and wait for the owner's approval** before starting the next phase.

There is exactly one exception to "pause only at phase end": the database architecture ADR (section 7). Write it, then stop and wait for the owner's approval before writing any database code.

Apart from that exception, do not stop for approval inside a phase. Make reasoned decisions, record them in ADRs, and surface them in the phase report. If something blocks you and cannot be resolved by evidence, note it in the report, take the safest reversible option, and continue.

### 5.2 Git

- One branch per phase, named `phase-<n>-<short-name>` (for example `phase-1-core-gateway`).
- Commit in small logical steps with clear messages. Each commit should leave the project in a runnable state where practical.
- Code, tests, and the docs they affect go in the same commit.
- Do not merge to `main` yourself. The owner merges after approving the phase report.
- Never commit secrets. Keep `.env.example` current and `.env` ignored.

### 5.3 Reporting

Be direct and factual. Lead with the outcome. Report failures as plainly as successes. Do not pad reports or claim more than the evidence supports.

## 6. Tech stack and tooling

| Area | Decision |
|---|---|
| Language and API | Python, FastAPI, Pydantic |
| Package and environment manager | **uv** (`pyproject.toml`, lockfile committed, Python version pinned) |
| Database | PostgreSQL |
| ORM and driver | **SQLAlchemy async** with an async driver (asyncpg unless your ADR justifies otherwise) |
| Migrations | Alembic, configured for the async setup |
| Testing | Pytest |
| Metrics and dashboards | Prometheus, Grafana |
| Packaging | Docker, Docker Compose |
| CI/CD | GitHub Actions |
| API docs | OpenAPI / Swagger generated from the app |
| Frontend | Lightweight web UI, built late (Phase 6) |

Formatter, linter, type checker, and the exact Python version are not yet decided. Propose them in Phase 0 with reasoning in an ADR and wait for approval at the end of Phase 0. Use type hints throughout.

All commands run through uv (for example `uv run pytest`). Do not use bare `pip install` or hand-managed virtual environments.

## 7. Database architecture: justify before you implement

The owner wants async SQLAlchemy, and wants you to **justify the database architecture before writing database code**.

Before implementing the database layer (Phase 0), write and commit an ADR covering at least:

- Engine, session, and connection-pool setup and lifecycle in FastAPI (dependency scoping, startup/shutdown).
- Transaction boundaries and who owns them (request handler, service layer, or repository).
- Whether to use a repository layer and why or why not.
- How Alembic runs against the async setup.
- Logical separation of high-volume operational data (requests, metrics) from configuration data (providers, models, policies).
- How essential request and usage records are persisted **durably**. They must not depend on in-process background tasks that can lose data on a crash or restart. If you propose any asynchronous write path, justify its failure behaviour.
- Indexing and retention approach for the requests table.
- How tests get a database (isolation, speed, determinism).
- Alternatives you considered and rejected, with reasons.

Then **stop and wait for the owner's approval of the ADR.** This is the only mid-phase approval gate. Do not write database code (models, sessions, engine setup, migrations) until the ADR is approved. You may complete non-database Phase 0 work while you wait for the review.

After approval, implement exactly what the ADR says. If implementation proves the ADR wrong, write a superseding ADR instead of drifting from it, and wait for the owner's approval of that ADR before continuing database work.

## 8. Architecture

Use one PostgreSQL database with three logical schemas: `config` for registry, pricing and policy data, `operational` for requests and attempts, and `evaluation` for datasets and results. Each request has zero or more attempts. A blocked transition is a routing event, never a provider call. In Phase 3 store the estimated cost and applicable pricing version per attempt. Preserve historical estimates when rates change.

### 8.1 Request path

```text
Applications
   |
API layer (auth, validation, request ID)
   |
Request processor
   |
Routing engine
   |
Reliability engine (timeouts, retries, fallback, circuit breakers)
   |
Provider adapters: Gemini | Ollama | Mock
   |
Response normalization
   |
Client response

Cross-cutting: usage and cost, observability (Postgres records, Prometheus, Grafana)
Separate runner: evaluation engine (datasets, runs, reports, CI gate)
Management: admin API and dashboard
```

### 8.2 Components and boundaries

| # | Component | Single responsibility | Phase |
|---|---|---|---|
| 1 | API layer | Accept requests, validate, assign request ID, return normalized responses and structured errors | 1 |
| 2 | Auth | Verify hashed gateway keys, map key to application, enforce model permissions | 1 (minimal) |
| 3 | Provider adapters | Translate the common interface to each provider; nothing else | 1 |
| 4 | Model registry | Providers, models, capabilities, context limits, pricing configuration | 1 |
| 5 | Routing engine | Choose provider and model from request and policy; record why | 1, rules in 2 |
| 6 | Reliability engine | Timeouts, retries, backoff, Retry-After, circuit breakers, fallback | 2 |
| 7 | Usage and cost | Token counts and estimated cost from configurable pricing | 3 |
| 8 | Observability | Request records, Prometheus metrics, Grafana dashboards | 3 |
| 9 | Evaluation engine | Datasets, runs, deterministic evaluators, reports, thresholds | 4 |
| 10 | CI gate | Run evaluations in CI; fail on threshold violations | 5 |
| 11 | App management and dashboard | Admin API and UI for keys, budgets, rate limits, routing policies | 6 |

Rules:

- Modules talk through explicit schemas and interfaces, not shared internals.
- Provider adapters all implement one common interface. Provider-native request and response formats never leave the adapter.
- The evaluation engine has its own data and runner and is independent of ordinary request handling (see open decision P2 for how it reaches models).
- Pricing, model capabilities, and context limits are configuration, never hardcoded.

## 9. Phases

| Phase | Focus | Deliverable |
|---|---|---|
| 0 | Foundation: repo structure, conventions, uv setup, config, database ADR and setup, Alembic, test infrastructure, Docker Compose, **API contract** | Clean runnable foundation and a documented API contract |
| 1 | Core gateway: unified API, provider interface, Gemini, Ollama, mock, model registry, request history, minimal auth, manual routing | An application reaches multiple providers through one gateway |
| 2 | Reliability and rule-based routing: retries, timeouts, error classification, fallback, circuit breakers, provider health, scripted mock failures | Controlled, demonstrable failure recovery |
| 3 | Observability and cost: telemetry, latency, tokens, cost estimates, Prometheus, Grafana, request explorer API | Operational behaviour can be inspected |
| 4 | Evaluation: datasets, benchmark runs, deterministic evaluators, comparisons, reports, history | Reproducible model comparison |
| 5 | Evaluation-gated CI: thresholds, regression detection, machine-readable reports, failing CI | Changes are tested before deployment |
| 6 | Platform management: app and key management, permissions, rate limits, quotas, budgets, routing policy management, dashboard | Usable by multiple independent applications |
| 7 | Future: streaming, performance-aware routing, multi-tenancy, prompt management, A/B testing, LLM-as-a-judge, tracing, more providers | Not in scope until the owner starts it |

**Current phase: 0.**

## 10. Key specifications (summary; the master spec is authoritative)

### 10.1 API

- Single endpoint `POST /v1/chat/completions` taking a standardized chat request and returning a normalized response.
- Response includes request ID, model, provider, choices, usage (input and output tokens), and latency in ms.
- Errors are structured: type, message, request ID, retryability.
- Provider-specific capabilities that cannot be normalized go in explicit extension fields, never silently dropped.
- The exact schema is the first Phase 0 deliverable. Document it (OpenAPI plus a short prose contract) before implementing handlers.

Accept aliases and provider-qualified IDs for manual selection and reserve `auto` for rule-based routing. Define JSON Schema mode in Phase 0 and enforce it from Phase 1. Return null for unavailable token counts and add explicitly labelled estimates where feasible in Phase 3. Use FastAPI with /docs, /redoc, /openapi.json, /health/live, /health/ready and /metrics. Restrict operational access appropriately.

### 10.2 Routing

- MVP: manual routing (the application names the model) and rule-based routing (policies on task category, capabilities, context size, cost limits, provider availability, per-application rules).
- Every routed request records: original request metadata excluding message content, selected provider and model, strategy, applied policy, reason for selection, fallback history.
- Performance-aware and adaptive routing are future work. Do not build them.

### 10.3 Reliability

| Failure | Behaviour |
|---|---|
| HTTP 429 | Respect Retry-After, then apply retry or fallback policy |
| HTTP 503 | Retry with exponential backoff, or fall back |
| Timeout | Retry within the request deadline, or fail over |
| HTTP 401 | Stop retrying; report a credential failure |
| HTTP 400 | Report an invalid request; no blind failover |
| Malformed response | Record a protocol failure; apply configured policy |

Retries are always bounded and never exceed the request deadline. Permanent client errors are never retried. Circuit breakers and provider health tracking are required.

### 10.4 Mock provider

Deterministic, with scripted scenarios: success, 429, 503, timeout, 401, 400, malformed response, Retry-After, quota exhaustion, and sequences of failures followed by success. Must work with no network access. Fault-injection modes are available only in development and test configuration, never in production configuration.

### 10.5 Evaluation

- Datasets: test case ID, input prompt, expected output or behaviour, criteria, metadata, tags. One dataset runs against many models.
- Evaluators (MVP, deterministic): exact match, keyword and rule-based, JSON and schema validation, structured-output validation, reference-based, similarity-based.
- Every score states which evaluator produced it. LLM-as-a-judge is future work, and its scores are never presented as objective ground truth.
- Reports include dataset details, models, timestamp, totals, successes and failures, quality metrics, latency statistics, token use, estimated cost, per-test results, comparison, and identified weaknesses. Runs are stored so they can be compared over time.
- Evaluation must not block the API server.

### 10.6 Observability and records

- Postgres request record (source of truth): request ID, timestamp, application ID, requested model, selected provider and model, duration, token usage, estimated cost, HTTP status, retry and fallback info, routing decision, evaluation reference.
- Prometheus metrics: request count, latency (including P95 and P99), error rate, provider health, tokens, estimated cost, retries, fallbacks, evaluation results.
- Prompt and response content is **not stored by default**. Storing it requires explicit configuration and privacy controls.
- Structured logging, with secrets and content redacted.

### 10.7 Security

- Gateway API keys are stored hashed. Keys can be revoked.
- Provider credentials come from environment variables in the MVP.
- Validate all input. Authenticate and authorize every request.

### 10.8 Data model entities

Providers, Models, Applications, API keys, Requests, Routing policies, Evaluation datasets, Evaluation runs, Evaluation results; Prompt versions are future. Use foreign keys, indexes, constraints, and timestamps. Detailed fields are in the master spec; define the schema through the database ADR and migrations.

## 11. Testing rules

Testing is part of every phase, not a final task.

- **Unit:** adapters, validation, normalization, routing decisions, error classification, retry logic, cost calculation, evaluation metrics.
- **Integration:** gateway to Gemini, Ollama, and mock; database persistence; fallback; authentication; usage recording.
- **Reliability:** rate limits, outages, timeouts, invalid credentials, malformed responses, repeated failures, recovery after a circuit breaker opens. Assert that permanent errors are not retried and deadlines are not exceeded.
- **Evaluation:** deterministic scoring, dataset execution, aggregates, historical comparison, threshold failures.
- **End to end:** register provider and model, create application and key, submit a request, receive a normalized response, inspect history and usage, run a benchmark, inspect its report.
- **CI on every pull request:** lint and format, type checks, unit tests, integration tests with deterministic mocks, evaluation regression tests, build verification.
- Live external API tests (real Gemini, real Ollama) are separate, opt-in jobs. Ordinary CI must never depend on them.
- Tests must be deterministic. No sleeps as synchronization where an event or a fake clock will do.

## 12. Documentation rules

- Every architectural decision gets an ADR in `docs/adr/` (context, options considered, decision, consequences). Superseded ADRs are marked, not deleted.
- Keep these current: `README.md` (setup), API contract, architecture doc, troubleshooting guide, `.env.example`, this file, and a changelog.
- Docs change in the same commit as the code they describe.
- Do not leave TODO placeholders in committed docs; list known gaps in the phase report.

## 13. Approved decisions

Follow [the master specification](docs/MASTER_SPEC.md), especially section 8.3.1. Enforce privacy before dispatch and on each transition. Default to denial on uncertainty. Never export restricted content through evaluation or telemetry. Verify prohibited paths with zero outbound calls. Cover both manual and automatic selection, structured JSON and text. Defer streaming.

- **P1:** Minimal auth (applications table, hashed keys, create and revoke) is built in Phase 1, not Phase 6.
- **P2:** The evaluation engine calls models through an internal gateway interface so it reuses adapters, retries, and cost tracking.
- **P3:** Initial observability uses Grafana, Swagger, and a request-explorer API; the custom dashboard moves to Phase 6.
- **P4:** MVP routing is manual plus rule-based only.
- **P5:** Provider credentials come from environment variables in the MVP.
- **P6:** The API contract is the first Phase 0 deliverable.

## 14. Out of scope for the MVP

Kubernetes, distributed workers, Redis, Celery, Terraform, multi-region architecture, autonomous or adaptive model selection, enterprise SSO, advanced RBAC, large-scale multi-tenancy, full agent orchestration, elaborate frontend, LLM-as-a-judge, A/B testing, prompt management. Deployment beyond local Docker Compose is also out of scope. These are future opportunities, not rejected ideas. Do not build them, and do not add hooks "just in case".

## 15. Definition of done

**Per phase:** the deliverable in section 9 works, tests for it pass and you have run them, docs are updated, the phase report is written, and the owner has approved.

**Project:** Phase 6 management and privacy acceptance checks pass, one gateway endpoint reaches multiple providers; requests are handled reliably; operational metrics are recorded; costs are estimated; models can be benchmarked; evaluation regressions can block CI; and the system deploys locally from documented instructions, from a clean environment.

Required final deliverables: working source, organized repository, schema and migrations, provider and API documentation, Docker Compose configuration, Prometheus configuration, Grafana dashboards, automated tests, GitHub Actions workflow, evaluation datasets and reports, architecture documentation, setup guide, `.env.example`, and a troubleshooting guide.

## 16. Phase 0 handoff

Read the [phase plan](docs/phases/phase-0.md). Discuss architectural trade-offs with Mahek and keep learning topics separate. ADR 0001 is approved. Start each module with failing tests. The primary agent implements while an independent subagent tests and audits interactions. Keep standalone exercises out of the repository. Use the [roadmap](docs/ROADMAP.md) to track evidence and sign-off.
