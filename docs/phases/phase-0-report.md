# Phase 0 review

The owner approved ADR 0001 before database work. This branch contains the contract, toolchain, API process, diagnostic page, Postgres schemas, Compose deployment and CI. No live inference, provider adapters, application keys, usage accounting or routing are implemented in Phase 0.

## Evidence

- The independent auditor ran the initial 22 cases before source modules existed. Missing imports failed as expected. Migration and HTTP cases also failed before those features landed. Regression tests caught numeric booleans, OpenAPI error mismatch and an invalid null enum on round-trip. The primary agent fixed these issues.
- On Python 3.13 with PostgreSQL 17, the auditor and implementer each observed 48 passing tests with zero skips. Locked dependency sync, Ruff format and lint, and strict mypy over src and tests passed.
- Verified migration from an empty database, downgrade to base on a disposable database, upgrade and repeated upgrade to 0001_schemas. There is no previous production revision. Tests exercise transaction rollback, pool timeout, cancellation and reuse of the sole connection.
- Built the non-root image using the trusted CA secret described in troubleshooting. An initial file permissions failure in Compose was fixed by granting the runtime read access to application files. The migration exited successfully and the API started.
- With the Compose database stopped, liveness returned 200 and readiness returned 503 with a request ID. Restarting the database restored 200 without an API restart.
- Chromium at 390 and 1280 pixels showed two successful probes and fresh IDs after clicking Run checks. Both OpenAPI documents passed standalone specification validation.

- The initial GitHub Actions smoke check encountered a connection reset immediately after container startup. Retry transient transport errors within a bounded window and still require readiness to succeed.

## Scope and follow-up

Operational checks assume local or private access. No live provider requests, production data or external model credentials were used. PostgreSQL integration tests require an explicit TEST_DATABASE_URL. A single worker exposes per-process HTTP counts. Phase 3 adds operational dashboards.

Review the foundation and tooling selection before Phase 1. The owner controls merging.
