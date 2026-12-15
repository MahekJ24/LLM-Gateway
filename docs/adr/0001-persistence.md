# ADR 0001 · Durable request accounting

**Proposed. Awaiting Mahek’s approval.** No database implementation yet.

## Context

A provider can bill a request before the gateway receives its response. A Postgres transaction cannot make an external provider call atomic. Preserve evidence of incomplete work without retaining prompts or outputs.

## Proposal

- Create one SQLAlchemy async engine per process with asyncpg at startup. Bound pool size, overflow and checkout time across API and runner. Dispose on shutdown. Inject a session factory and give each concurrent operation its own short-lived session.
- The service owns transactions. Use focused query functions for recurring operations. A generic repository would obscure transaction ownership and add little while Postgres is the only target.
- Commit request metadata before dispatch and an attempt record before each call. Release connections during inference. Commit outcomes and known usage before another attempt. Finalize the last attempt and request together before returning success.
- If initial persistence fails, do not dispatch. If final persistence fails, retry only the idempotent database update within a bounded budget. On unresolved failure return an explicit non-retryable accounting error with request ID. Never replay inference automatically. Reconcile stale pending attempts as indeterminate after their deadline. Lost usage may remain unknown. This trades response availability for auditable accounting and cannot guarantee recovery of uncommitted provider results.
- Separate configuration, operational history and evaluation tables logically in one database. Link attempts by request ID and unique sequence. Index request IDs and application plus descending timestamp. Add other indexes only after measuring queries. Apply configurable retention in bounded batches with dependent rows handled transactionally. Keep deletion disabled until the retention period is agreed.
- Run Alembic as a single deployment step using an async connection and run_sync. Avoid per-worker startup migration races. Test upgrades against disposable Postgres databases, isolated per worker. Use rollback for single-transaction tests and clean databases for multi-commit crash tests.

## Alternatives and checks

In-process background writes lose records on crash. Holding a transaction across inference occupies scarce connections. A durable queue adds another service and still cannot guarantee atomic provider billing. Measure the extra commit latency with the mock before optimizing.

Test database loss before dispatch, after provider success and between attempts. Interrupt a worker and verify pending records survive restart. Check concurrent uniqueness and ensure unknown cost never becomes zero.

## Owner decision · Option B selected for now

If inference succeeds but the final accounting write remains unconfirmed after bounded, idempotent database retries, withhold the answer. Return a structured accounting error with the request ID and retryable=false. Do not repeat inference or fall back. The provider may already have charged for this request. Clients must avoid automatic resubmission.

Verify that a lost commit acknowledgement never causes a second provider call or duplicate usage entry. Test client retry behaviour separately because SDKs may ignore the retryable field.

This decision covers only the accounting failure policy. The wider database design still requires owner approval before implementation.
