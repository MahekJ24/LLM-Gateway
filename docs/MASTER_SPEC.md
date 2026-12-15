# LLM Gateway: Master Document

Owner: Mahek | Version 0.4 | Last updated: 15 December 2026 | Status: living document

## 1. About this document

This is the single source of truth for the LLM Gateway project: its context, scope, architecture, specifications, roadmap and the rules the AI coding agent works under. It is a living file. Every material change is versioned in the change log (section 19), and every architectural decision is recorded with its reasoning in the decision log (section 18).

Status labels used throughout:

- **Decided**: confirmed by the owner.
- **Proposed**: drafted here and awaiting the owner's confirmation.
- **Future**: deliberately outside the MVP.

## 2. Project context

### 2.1 What it is

LLM Gateway is a self-hosted infrastructure platform. Applications reach multiple LLM providers through one API. On top of that, the platform adds routing, reliability, observability, cost tracking and model evaluation. The working name is simply 'LLM Gateway'. An earlier idea called ModelMesh was merged into this project, so there is one project and one name.

### 2.2 Why it exists

- Integrating several providers, and surviving their outages and rate limits, is repeated work for every LLM application.
- Model and prompt changes can silently degrade quality. There should be a measurable gate before a change ships.
- It is a standalone portfolio project combining GenAI and DevOps practice, with a focus on GenAI and cloud engineering. A hosted service is a possible post-MVP direction.

### 2.3 How it is built

- Built by Mahek as a deliberate, phase-gated project with living documentation.
- An AI coding agent produces most production code, tests and implementations, under the rules in section 16. Mahek owns the architecture and approves each phase before the next begins.
- Local, self-hosted deployment with Docker Compose. Deployment beyond that is out of scope for this version of the document.

### 2.4 Core proposition

One platform to connect, operate, evaluate and observe multiple AI models.

## 3. Vision

The goal is not a model comparison website or a thin API proxy. It is an operational control center for LLM-powered applications that helps a developer answer five questions:

1. Which models can my applications use?
2. Which model should handle a particular request?
3. How reliable and fast are my models?
4. How much are my applications spending on AI?
5. How do I make sure model and prompt changes do not degrade quality?

The platform rests on three capabilities: **model intelligence** (capabilities, performance, quality, cost), **infrastructure reliability** (requests, failures, routing, availability) and **continuous quality assurance** (measure changes, detect regressions, block bad configurations).

## 4. Target users

- **Individual developers** (primary for the MVP): personal projects, agents and automation. Needs: one API for many providers, easy model switching, central credentials, usage and cost visibility, benchmarking, simple local setup.
- **Teams and organizations** (Future): shared provider configuration, per-application keys, project-level usage, permissions, budgets, prompt versioning, audit logs.

## 5. Scope

### 5.1 Mandatory MVP features

1. Unified API gateway.
2. Multiple provider integration: Gemini, Ollama and a deterministic mock provider.
3. Model registry.
4. Manual and rule-based routing.
5. Retries, timeouts and fallback.
6. Circuit breakers.
7. Request identifiers and persisted request history.
8. Token and cost estimation.
9. Basic metrics (Prometheus, Grafana).
10. Dataset-based model benchmarking with deterministic evaluation and reports.
11. Evaluation-gated CI.
12. Docker Compose local deployment.
13. Automated tests and a CI pipeline.

14. Protected management API and lightweight dashboard, application controls, key rotation, quotas, budgets, audit history and routing policy management. Phase 6 closes MVP v1.0.
15. Privacy enforcement across routing, observability and evaluation.

### 5.2 Excluded from the MVP (future opportunities, not rejected)

Kubernetes, distributed workers, Redis, Celery, Terraform, multi-region architecture, autonomous or adaptive model selection, enterprise SSO, advanced RBAC, large-scale multi-tenancy, full agent orchestration, elaborate frontend, LLM-as-a-judge, A/B testing and prompt management.

## 6. Engineering principles

Project principles:

1. **Reliability before intelligence.** Predictable routing beats impressive but unreliable autonomy.
2. **Evaluation before optimization.** No model-selection optimization without measured data.
3. **Observability from day one.** Every important operation leaves traceable data.
4. **Provider independence.** Provider-specific code stays inside its adapter.
5. **Modularity over premature complexity.** Clean interfaces, no unnecessary distributed infrastructure.
6. **Real functionality over visual completeness.** Every dashboard element shows real data or is visibly labelled as demonstration data.
7. **Reproducibility.** Benchmarks and tests give repeatable results wherever possible.
8. **Security by design.** Credentials, prompts and responses are handled responsibly.
9. **Incremental delivery.** Each phase leaves a working, tested system.
10. **Documented decisions.** Every architectural decision has recorded reasoning.

Owner's working rules, applied to all work:

- **Evidence over assumption.** No speculative complexity.
- **Fail loud.** Errors are explicit and never silently swallowed.
- **Single responsibility.** Each component does one thing cleanly.
- **Corrections are authoritative.** A correction from the owner is applied fully, not partially.
- **Living documentation.** Docs are versioned first-class assets, maintained with the code.

## 7. Architecture

### 7.1 Request path

```text
Applications (A, B, C)
        |
   API layer  -- authentication and validation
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

### 7.2 Components and boundaries

| # | Component | Single responsibility | Depends on | Phase |
| --- | --- | --- | --- | --- |
| 1 | API layer | Accept requests, validate, assign request ID, return normalized responses and structured errors | 2, 4, 5 | 1 |
| 2 | Auth | Verify hashed gateway keys, map key to application, enforce model permissions | Database | 1 (minimal) |
| 3 | Provider adapters | Translate the common interface to each provider; nothing else | none | 1 |
| 4 | Model registry | Providers, models, capabilities, context limits, pricing configuration | Database | 1 |
| 5 | Routing engine | Choose provider and model from request and policy; record why | 4 | 1, rules in 2 |
| 6 | Reliability engine | Timeouts, retries, backoff, Retry-After, circuit breakers, fallback | 3, 5 | 2 |
| 7 | Usage and cost | Token counts and estimated cost from configurable pricing | 4 | 3 |
| 8 | Observability | Request records, Prometheus metrics, Grafana dashboards | All request paths | 3 |
| 9 | Evaluation engine | Datasets, runs, deterministic evaluators, reports, thresholds | 3, 4, 6 | 4 |
| 10 | CI gate | Run evaluations in CI and fail on threshold violations | 9 | 5 |
| 11 | App management and dashboard | Admin API and UI for keys, budgets, rate limits, routing policies | 2, 5, 7 | 6 |

Boundary rules:

- Provider-specific request and response formats never leave their adapter.
- The routing engine contains no provider API logic.
- The evaluation engine has its own data and runner and is independent of ordinary request handling. It reaches models through an internal gateway interface (see decision P2).
- Modules communicate through explicit schemas and interfaces.

## 8. Functional specifications

### 8.1 Provider and model registry

Register providers with credentials and endpoints. Support several models per provider. Enable or disable providers and models. Check connectivity and model availability. Support local model endpoints (Ollama).

Every model has one internal representation: model ID, provider ID, display name, provider model name, context window, input and output capabilities, pricing configuration, availability status, enabled status and configuration metadata. Pricing and capabilities are configuration, never hardcoded.

Providers in the MVP: Google Gemini API, Ollama and the deterministic mock provider. Future: OpenAI, Anthropic and other compatible hosted or self-hosted providers.

### 8.2 Unified API

A single endpoint, `POST /v1/chat/completions`, accepts a standardized chat request and returns a normalized response. The application never needs to know a provider's native API.

Target a documented subset of OpenAI Chat Completions with gateway extensions. Support non-streaming text and structured JSON, named models and automatic rule-based selection. Reject unsupported options explicitly. Verify supported client behaviour before advertising compatibility. Streaming is deferred until stable.

The exact schema is the first deliverable of Phase 0 and is documented before implementation. Minimum contents:

| Direction | Fields |
| --- | --- |
| Request | model, messages (role, content), temperature and other generation parameters, optional routing hints |
| Response | request ID, model, provider, choices (assistant message), usage (input tokens, output tokens), latency in ms |
| Error | structured error with type, message, request ID and retryability |

Rules: authenticate with gateway-issued keys, validate parameters, resolve the requested model, return structured and traceable errors, and expose provider-specific capabilities that cannot be normalized through explicit extension fields instead of silently dropping them.

Accept aliases and provider-qualified IDs for manual selection and reserve `auto` for rule-based routing. Define JSON Schema mode in Phase 0 and enforce it from Phase 1. Return null for unavailable token counts and add explicitly labelled estimates where feasible in Phase 3. Use FastAPI with /docs, /redoc, /openapi.json, /health/live, /health/ready and /metrics. Restrict operational access appropriately.

### 8.3 Routing

Routing evolves in stages:

1. **Manual** (MVP): the application names the model.
2. **Rule-based** (MVP): administrators configure policies using task category, required capabilities, context size, cost limits, provider availability and per-application rules.
3. **Performance-aware** (Future): latency, error rate, provider health, estimated cost and evaluation results.
4. **Advanced** (Future): multi-objective routing, adaptive routing, recommendations, controlled traffic splitting.

Routing must be transparent. Every routed request records the original request metadata excluding message content, the selected provider and model, the strategy, the applied policy, the reason for selection and any fallback history. The platform must never silently switch models in a way that violates an application's requirements.

### 8.3.1 Privacy and fallback

Resolve the application policy before any outbound call. Missing, invalid or ambiguous mandatory policy denies routing. Omitted optional request restrictions inherit the valid application policy. Intersect provider sets, model permissions and capabilities. Requests can narrow permissions only. Privacy takes priority over availability, price and performance.

| Policy | Eligible destinations |
| --- | --- |
| flexible | Any otherwise permitted provider |
| provider_restricted | Only the explicit allowlist |
| local_only | Verified same-host inference only, including from a container to its host |

A provider name alone proves nothing about locality. Exclude unverified destinations and hosted endpoints for local-only traffic. Trusted remote private infrastructure is a future classification. Apply the same checks to initial selection and every retry or fallback. Check context limits and output capabilities before sending content.

Cross-provider fallback requires explicit application authorization. For a named model, substitution additionally requires request opt-in. Automatic selection may use authorized application defaults. Deny transitions when authorization is uncertain. If no permitted fallback remains, return a structured failure with a request ID and a safe reason. Log selection, attempts, blocked transitions and failure categories without content or secrets.

Apply equivalent restrictions to evaluations and dataset movement. Logs, traces, metric labels, reports, CI artifacts and error bodies must never forward restricted content to unauthorized services. Keep ordinary history content-free. Test with instrumented transports and assert zero unauthorized calls, even during failures.

### 8.4 Reliability and fault tolerance

Required: configurable timeouts, bounded retries, exponential backoff, Retry-After handling, failure classification, fallback models, circuit breakers, provider health tracking, request deadlines, and failure and recovery logging.

| Failure | Expected behaviour |
| --- | --- |
| HTTP 429 | Respect retry guidance, then apply retry or fallback policy |
| HTTP 503 | Retry with backoff or use fallback |
| Timeout | Retry within the deadline or fail over |
| HTTP 401 | Stop retrying and report a credential failure |
| HTTP 400 | Report an invalid request; no blind failover |
| Malformed response | Record a protocol failure and apply the configured policy |

Retries are always bounded and never exceed the request deadline. Permanent client errors are never retried.

### 8.5 Mock provider

The mock provider is deterministic and supports scripted scenarios: success, 429, 503, timeout, 401, 400, malformed response, Retry-After, quota exhaustion, and sequences of failures followed by success. It lets the reliability engine be tested without real outages or network access. Fault-injection modes are restricted to development and testing and are unavailable in production configuration.

### 8.6 Evaluation and benchmarking

Evaluation separates operational performance from answer quality.

- **Basic benchmarking:** latency, throughput, error rate, input and output tokens, estimated cost, completion rate, JSON and schema validity.
- **Datasets:** Support versioned JSON/JSONL import and export plus database-backed management. Keep restricted inputs out of public fixtures. Each case includes test case ID, input prompt, expected output or behaviour, evaluation criteria, metadata, tags. The same dataset runs against multiple models.
- **Evaluators:** exact match, keyword and rule-based, JSON and schema validation, structured-output validation, reference-based comparison, similarity-based. LLM-as-a-judge is Future, and its scores are never presented as objective ground truth.
- **Attribution:** every score states which evaluator produced it.
- **Comparison:** multiple models against identical datasets (pass rate, latency, cost, schema validity).
- **Reports:** dataset details, models tested, timestamp, totals, successes and failures, quality metrics, latency statistics, token use, estimated cost, individual results, model comparison, identified weaknesses.
- **History:** compare runs over time to detect quality degradation, latency or cost changes and prompt regressions.

### 8.7 Observability

Categories: performance (average, median, P95, P99 latency, throughput), reliability (success and error rates, timeouts, retries, fallbacks, provider availability), usage (request volume, tokens by application and model), cost (by model, application, period) and quality (pass rates, schema failure rate, regressions).

Prometheus collects operational metrics and Grafana displays them. Postgres holds the structured request record, which is the source of truth for request history.

Each request record contains: request ID, timestamp, application ID, requested model, selected provider and model, duration, token usage, estimated cost, HTTP status, retry and fallback information, routing decision and an evaluation reference when applicable.

Prompt and response content is not stored by default. Storing it requires explicit configuration and privacy controls. Essential request and usage records are persisted durably in Postgres and must not depend on in-process background tasks that can lose data.

### 8.8 Cost and usage

Track tokens, calculate estimated cost from configurable pricing (input and output rates and any other billable dimensions), and show spending by model and application, daily and monthly. Phase 6 covers budgets and request and token limits. Alerts are future work. All costs are labelled estimates unless verified billing data exists.

### 8.9 Access control and application management

MVP (minimal, Phase 1): applications table, hashed gateway keys, a way to create and revoke them, and per-key model permissions.

Phase 6: key rotation, rate limits, token limits, budgets, audit logs and admin API. Redaction applies from the first log.

Future: user accounts, RBAC, organizations and teams, project permissions, multi-tenant isolation, per-tenant quotas.

### 8.10 Prompt and configuration management (Future)

Prompt templates, versioning, model-specific parameters, configuration history, comparison, A/B testing and rollback. Prompt versions are evaluated against datasets and integrated with the CI gate.

### 8.11 Dashboard

The gateway must be fully usable without a dashboard. Before Phase 6, Swagger/OpenAPI, Grafana and a request-explorer API cover the needs. A lightweight custom dashboard arrives in Phase 6 with these sections: Overview, Providers and Models, Routing, Request Explorer, Evaluations, Observability, Cost and Usage, Applications and API Keys, Settings. No fake metrics; demonstration data is visibly labelled.

## 9. Data model

Use one PostgreSQL database with three logical schemas: `config` for registry, pricing and policy data, `operational` for requests and attempts, and `evaluation` for datasets and results. Each request has zero or more attempts. A blocked transition is a routing event, never a provider call. In Phase 3 store the estimated cost and applicable pricing version per attempt. Preserve historical estimates when rates change.

Use foreign keys, indexes, constraints and timestamps. Separate high-volume operational data from configuration data logically. Never store raw provider credentials in plaintext.

| Entity | Key fields |
| --- | --- |
| Providers | ID, name, type, endpoint configuration, credential reference, status |
| Models | ID, provider ID, display name, provider model name, capabilities, pricing, context limits, status |
| Applications | ID, name, description, created timestamp |
| API keys | ID, application ID, hashed key, permissions, expiration, status |
| Requests | ID, application ID, requested model, selected model, status, latency, token usage, estimated cost, timestamp, routing and fallback data |
| Routing policies | ID, name, conditions, preferred models, fallback configuration, priority |
| Evaluation datasets | ID, name, description, version, test cases |
| Evaluation runs | ID, dataset ID, model ID, timestamp, aggregate metrics, status |
| Evaluation results | ID, run ID, test case ID, output reference, score, evaluator, pass or fail |
| Prompt versions (Future) | ID, version, content, configuration, created timestamp |

## 10. Technology stack (Decided)

| Area | Choice |
| --- | --- |
| Backend | Python, FastAPI |
| Validation | Pydantic |
| Database | PostgreSQL, SQLAlchemy, Alembic |
| Providers | Native SDKs or HTTP clients; Ollama locally |
| Metrics | Prometheus, Grafana |
| Packaging | Docker, Docker Compose |
| Testing | Pytest |
| CI/CD | GitHub Actions |
| API docs | OpenAPI / Swagger |
| Frontend | Lightweight web UI, built late |

Do not add Celery, Kubernetes, Terraform, Redis or other distributed infrastructure without a demonstrated requirement recorded in the decision log.

## 11. Non-functional requirements

- **Reliability:** provider failures never crash the gateway; retries and timeouts are bounded; request IDs are consistent end to end; failure behaviour is testable deterministically.
- **Performance:** low gateway overhead; asynchronous I/O for provider calls; gateway latency measured separately from provider latency; benchmarks never block the API server.
- **Security:** hashed gateway keys; secure credential handling; request validation; authentication and authorization; log redaction; no sensitive prompt content in logs by default; restricted dashboard access.
- **Maintainability:** responsibility-based modules, clear interfaces, type hints, automated tests, documented API contracts, migrations.
- **Portability:** local deployment, Docker Compose, environment-variable configuration, reproducible setup from a clean environment.

## 12. Roadmap

Each phase ends with a working, tested system, updated documentation and the owner's approval before the next phase starts.

| Phase | Focus | Deliverable |
| --- | --- | --- |
| 0 | Foundation: repository structure, conventions, environment, database, migrations, configuration, test infrastructure, Docker Compose, API contract | Clean, runnable foundation and a documented API contract |
| 1 | Core gateway: unified API, common provider interface, Gemini, Ollama, mock, model registry, request and response handling, request history, minimal auth, manual routing | An application reaches multiple providers through one gateway |
| 2 | Reliability and rule-based routing: retries, timeouts, error classification, fallback, circuit breakers, provider health, scripted mock failures | Controlled, demonstrable failure recovery |
| 3 | Observability and cost: telemetry, latency, tokens, cost estimates, Prometheus, Grafana, request explorer | Operational behaviour can be inspected |
| 4 | Evaluation: datasets, benchmark runs, deterministic evaluators, comparisons, reports, history | Reproducible model comparison |
| 5 | Evaluation-gated CI: thresholds, regression detection, machine-readable reports, failing CI | Changes are tested before deployment |
| 6 | Platform management: application and key management, permissions, rate limits, quotas, budgets, routing policy management, dashboard | Usable by multiple independent applications |
| 7 | Advanced (Future): streaming, performance-aware routing, multi-tenancy, prompt management, A/B testing, LLM-as-a-judge, tracing, more providers | Broader platform |

## 13. Testing strategy

Testing is part of every phase, not a final task.

- **Unit:** adapters, validation, normalization, routing decisions, error classification, retry logic, cost calculation, evaluation metrics.
- **Integration:** gateway to Gemini, Ollama and mock; database persistence; fallback; authentication; usage recording. Use mocks where needed so CI stays deterministic.
- **Reliability:** rate limits, outages, timeouts, invalid credentials, malformed responses, repeated failures, recovery after a circuit breaker opens. Verify permanent errors are not retried and deadlines are not exceeded.
- **Evaluation:** deterministic scoring, dataset execution, aggregates, historical comparison, threshold failures, visible evaluation failures.
- **End to end:** register provider and model, create application and key, submit a request, receive a normalized response, inspect history and usage, run a benchmark, inspect its report.
- **CI on every pull request:** formatting and linting, type checks, unit tests, integration tests with deterministic mocks, evaluation regression tests, build verification. Live external API tests are separate, opt-in jobs and never required for ordinary CI.

## 14. Acceptance criteria for the MVP

**Gateway**

- [ ] An external application reaches multiple providers through one API.
- [ ] At least two real provider integrations work.
- [ ] The mock provider supports deterministic testing.
- [ ] Responses follow a documented normalized schema.
- [ ] Errors are structured and traceable.

**Routing and reliability**

- [ ] Manual and rule-based routing work.
- [ ] Configured fallbacks work.
- [ ] Transient and permanent errors are distinguished.
- [ ] Retries are bounded.
- [ ] Circuit breakers operate correctly.

**Observability**

- [ ] Every request has a unique ID.
- [ ] Request history is persisted.
- [ ] Latency and error metrics are available.
- [ ] Token usage is recorded when available.
- [ ] Estimated cost is calculated where pricing exists.
- [ ] Prometheus and Grafana display operational metrics.

**Evaluation**

- [ ] Users can create datasets.
- [ ] One dataset runs against multiple models.
- [ ] Deterministic evaluators work.
- [ ] Comparison reports are generated.
- [ ] Historical runs are accessible.
- [ ] Evaluation thresholds can block CI.

**Security and deployment**

- [ ] Gateway API keys are hashed.
- [ ] Provider credentials are never exposed.
- [ ] Sensitive logging is controlled.
- [ ] Docker Compose deployment works.
- [ ] Database migrations work.
- [ ] Project documentation is complete.

**Engineering quality**

- [ ] Core modules have automated tests.
- [ ] Critical reliability scenarios have integration tests.
- [ ] CI passes.
- [ ] No major module is a non-functional placeholder.
- [ ] The project starts from a clean environment using documented instructions.

**Privacy and management**

- [ ] Automated tests cover permitted and denied cross-provider fallback, local-only outages, conflicting policies, invalid configuration and unsupported capabilities. Verify blocked transitions and sanitized telemetry.
- [ ] A second application cannot read or relax the first application's restrictions. Verify rotation, revocation, limits, budgets, protected dashboard access and policy edits through real requests.
- [ ] Round-trip a versioned dataset and verify restricted cases cannot leave authorized infrastructure.

## 15. Success metrics

Judge the project on engineering outcomes, not feature count: number of working providers and the time to add another; recovery in simulated transient failures and correct handling of permanent errors; reproducible benchmark datasets and accurate deterministic scoring; share of requests with usable telemetry and accuracy of token and cost attribution; coverage of critical modules, documentation completeness and reproducible deployment.

## 16. Rules for the AI coding agent

**Role.** Act as a senior backend, AI infrastructure and DevOps engineer. Implement, test, debug, document and configure deployment for the platform described here, under the owner's direction.

**Method.**

- Inspect the repository and environment before changing anything. Never overwrite working code without understanding it.
- Work one phase at a time. For each phase: explain the intended implementation, name the files and modules involved, implement, run the relevant tests, fix failures, update documentation, summarize what was done, list remaining limitations, and wait for approval before the next major phase.
- Start by producing an implementation plan, not the whole application.

**Hard rules.**

- No fake implementations made to look complete. No silently swallowed exceptions. No feature marked complete without testing its real behaviour.
- Never invent test results. If a live provider is unreachable, distinguish an environment failure from an implementation failure.
- Keep provider logic inside adapters, and keep modules single-purpose with explicit schemas between them.
- Use type hints, input validation, structured logging, database migrations and externalized configuration. Do not add technology that is not in section 10 without a recorded decision.
- Do not expose API keys or sensitive request content in logs or dashboards.
- Treat corrections from the owner as authoritative and apply them in full.
- Update this document and the project's context files when a decision or specification changes.

**Required final deliverables.** Working source code, organized repository, schema and migrations, provider and API documentation, Docker Compose configuration, Prometheus configuration, Grafana dashboards, automated tests, GitHub Actions workflow, evaluation datasets and reports, architecture documentation, setup guide, environment variable example file and a troubleshooting guide.

**Definition of done.** One gateway endpoint reaches multiple providers, requests are handled reliably, metrics are recorded, costs are estimated, models can be benchmarked, evaluation regressions can block CI, and the system deploys locally from documented instructions.

## 17. Approved decisions

| ID | Decision | Reasoning |
| --- | --- | --- |
| P1 | Build minimal auth (applications table, hashed keys, create and revoke) in Phase 1 | Acceptance criteria require hashed keys and request records reference application ID, but full management was scheduled for Phase 6 |
| P2 | The evaluation engine calls models through an internal gateway interface | Reuses adapters, retries and cost tracking instead of duplicating them; 'independent' then means own data and runner |
| P3 | Initial observability uses Grafana, Swagger and a request-explorer API; custom dashboard moves to Phase 6 | Operators can inspect the backend before the UI is built |
| P4 | MVP routing is manual plus rule-based only | Performance-aware routing needs metrics and evaluation data that will not exist yet |
| P5 | Provider credentials come from environment variables in the MVP | Satisfies 'never plaintext in the database'; encrypted storage can follow with its own decision |
| P6 | Define the API contract (request, response, error schema) as the first Phase 0 deliverable | Every other component depends on it |

## 18. Decision log

| Date | Decision | Reasoning |
| --- | --- | --- |
| 2026-12-15 | Merge the second gateway idea with ModelMesh into one project named LLM Gateway | The two specifications overlapped almost completely; building both would split effort |
| 2026-12-15 | Local, self-hosted, Docker Compose deployment first; deployment beyond that is out of scope for this version | Keep the MVP focused and avoid speculative infrastructure |
| 2026-12-15 | Stack as in section 10 | Maintainability, practical learning and straightforward local deployment |
| 2026-12-15 | No Celery, Kubernetes, Terraform or Redis in the MVP | Add only when a requirement is demonstrated |
| 2026-12-15 | An AI coding agent implements under the rules in section 16, with phase-gated approval | Owner keeps architectural control while using agent speed |
| 2026-12-15 | Approve P1–P6, section 8 privacy controls, API subset, dataset formats and Phase 6 MVP | Keep routing auditable and give application owners direct control before release |

## 19. Change log

| Version | Date | Change |
| --- | --- | --- |
| 0.1 | 2026-12-15 | Initial master document consolidating the earlier specification, the project merge, the component breakdown and open decisions P1 to P6 |
| 0.2 | 2026-12-15 | Consolidate approved scope, privacy tests, routing sequence and management acceptance criteria |
| 0.3 | 2026-12-15 | Confirm model identifiers, JSON Schema enforcement, token availability and FastAPI routes |
| 0.4 | 2026-12-15 | Record schema boundaries, attempt history and versioned cost estimates |
