# ADR 0001 · Durable request accounting

**Proposed. Awaiting Mahek’s approval.** No database implementation yet.

## Context

A provider can bill a request before the gateway receives its response. A Postgres transaction cannot make an external provider call atomic. Preserve evidence of incomplete work without retaining prompts or outputs.

## Proposal

- Create one SQLAlchemy async engine per process with asyncpg at startup. Bound pool size, overflow and checkout time across API and runner. Dispose on shutdown. Inject a session factory and give each concurrent operation its own short-lived session.
- The service owns transactions. Use focused query functions for recurring operations. A generic repository would obscure transaction ownership and add little while Postgres is the only target.
- Commit request metadata before dispatch and an attempt record before each call. Release connections during inference. Commit outcomes and known usage before another attempt. Finalize the last attempt and request together before returning success.
- If initial persistence fails, do not dispatch. If final persistence fails, retry only the idempotent database update within a bounded budget. On unresolved failure return an explicit non-retryable accounting error with request ID. Never replay inference automatically. Reconcile stale pending attempts as indeterminate after their deadline. Lost usage may remain unknown. This trades response availability for auditable accounting and cannot guarantee recovery of uncommitted provider results.
- Separate configuration, operational history and evaluation tables logically in one database. Link attempts by request ID and unique sequence. Index request IDs and application plus descending timestamp. Add other indexes only after measuring queries. Apply configurable retention in bounded batches with dependent rows handled transactionally. Keep deletion disabled until aggregation and recovery checks pass and cleanup is explicitly enabled.
- Run Alembic as a single deployment step using an async connection and run_sync. Avoid per-worker startup migration races. Test upgrades against disposable Postgres databases, isolated per worker. Use rollback for single-transaction tests and clean databases for multi-commit crash tests.

## Alternatives and checks

In-process background writes lose records on crash. Holding a transaction across inference occupies scarce connections. A durable queue adds another service and still cannot guarantee atomic provider billing. Measure the extra commit latency with the mock before optimizing.

Test database loss before dispatch, after provider success and between attempts. Interrupt a worker and verify pending records survive restart. Check concurrent uniqueness and ensure unknown cost never becomes zero.

## Owner decision · Option B selected for now

If inference succeeds but the final accounting write remains unconfirmed after bounded, idempotent database retries, withhold the answer. Return a structured accounting error with the request ID and retryable=false. Do not repeat inference or fall back. The provider may already have charged for this request. Clients must avoid automatic resubmission.

Verify that a lost commit acknowledgement never causes a second provider call or duplicate usage entry. Test client retry behaviour separately because SDKs may ignore the retryable field.

This decision covers only the accounting failure policy. The wider database design still requires owner approval before implementation.

## Approved data model

Use one PostgreSQL database with three logical schemas: `config` for registry, pricing and policy data, `operational` for requests and attempts, and `evaluation` for datasets and results. Each request has zero or more attempts. A blocked transition is a routing event, never a provider call. In Phase 3 store the estimated cost and applicable pricing version per attempt. Preserve historical estimates when rates change.

DB-02 preserves cross-schema transactions and foreign keys while keeping one deployment. The schemas share resources. DB-03 separates gateway outcomes from provider outcomes. Record one row per attempted dispatch, including retries. A pending row alone cannot prove a provider received the call.

DB-04 uses versioned rates and historical usage. Proposed MVP implementation: maintain rates locally with effective dates, units and currency. Use decimal arithmetic. Mark totals incomplete when billable attempts lack pricing or usage. Verify that a price change leaves prior estimates unchanged and retries contribute once per attempt.

Future option: a tool could retrieve validated current rates or request a current-price comparison. Keep this separate from historical accounting and send no request content. No live price lookup in the MVP.

## Approved lifecycle decisions

- DB-05. Group related statements in short transactions. Commit pending records before dispatch. Release the connection before inference and backoff. Use a new transaction to record the outcome. Roll back on failure.
- DB-06. Start development with one API worker, pool_size=5, max_overflow=5, pool_timeout=5 seconds and pool_pre_ping enabled. Open connections on demand. Bound waits by the remaining request deadline. Budget pools across all processes and tune after measuring contention.
- DB-07. Share one async engine and session factory per process. Use a fresh AsyncSession per unit of work, never shared across concurrent tasks. Close sessions on exit and dispose the engine at shutdown.

Verify with a one-slot test pool that another request can query while inference is paused. Also test rollback, cancellation and checkout timeout. The remaining architecture still needs review before implementation.

## Approved data access decisions

- DB-08. Share focused query functions that accept an explicit session. Keep the eligibility predicates consistent across gateway and evaluation. A repository interface may help if multiple backends appear. A second backend is unnecessary for the MVP.
- DB-09. The service groups related writes in one transaction and owns commit and rollback. Query helpers may flush. Never hold a transaction across inference.
- DB-10. Project the required fields into typed snapshots while the session is open. Keep ORM state inside the persistence boundary and recheck permissions before dispatch.

## Approved indexing and pagination principles

- DB-11. Design composite indexes around frequent queries. Start with (application_id, created_at DESC, id DESC) for recent requests and a unique (request_id, attempt_number) constraint for attempt history. Confirm names during schema design. Avoid redundant indexes on primary or unique keys.
- DB-12. Use keyset pagination for request history. Order by immutable creation time and unique ID descending. Resume strictly below the last pair. Enforce application authorization and filters on every page. Test equal timestamps and concurrent inserts.
- DB-13. Add specialized indexes, including partial indexes for failures, when measured workloads justify their maintenance cost.
- DB-14. Compare EXPLAIN (ANALYZE, BUFFERS) plans on representative PostgreSQL data. Check equivalent results, deep pages, insert and update overhead and index size before adopting optimizations.

## Approved retention decisions

- DB-15. Keep recent request details and daily usage, cost and reliability summaries.
- DB-16. Configure 30 days for requests, attempts and routing events, 365 days for daily summaries and 90 days for administrative audits. Retain referenced pricing versions. Preserve evaluation history until explicit deletion. Content capture stays off by default.
- DB-17. Recompute complete periods idempotently. Count logical requests separately from provider attempts. Preserve unknown usage, currency, pricing versions, latency sums and counts. Verify totals before expiry. Never rebuild from partially deleted data.
- DB-18. Run aggregation and cleanup as independent maintenance commands with dry-run support. Destructive cleanup defaults to off.
- DB-19. Delete eligible records and dependencies in bounded transactions. Skip unresolved requests and unreconciled periods. Test interrupted runs and safe resumption.
- DB-20. Defer partitioning and external archives until measurements justify them.

## Final review

DB-01 through DB-20 are recorded. The remaining proposal combines migration and test isolation. Apply reviewed Alembic revisions once before serving traffic through the async connection bridge. Test empty and prior-version upgrades against isolated PostgreSQL databases per worker. Roll back ordinary tests and reset disposable databases for multi-commit or crash tests. Full ADR approval remains pending before database implementation.
