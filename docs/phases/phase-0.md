# Phase 0 · Foundation plan

Branch `phase-0-foundation`. Baseline ad43549 contained a README heading only. This plan authorizes no database implementation. The owner approved P1–P6 in [the specification](../MASTER_SPEC.md).

## Work sequence

1. Review the [API draft](../api/chat.md). Write the exact OpenAPI schemas and valid and invalid examples before handlers. Check compatibility with the chosen client subset and verify generated schema consistency.
2. Record tooling rationale and check dependency support before pinning Python 3.13 in .python-version. Propose Ruff for combined formatting and linting, mypy for static checks and pytest for tests. Use pyproject.toml and commit uv.lock. Confirm tooling at phase review.
3. Under src/llm_gateway place startup and shutdown in main.py, settings and log filtering in core/, transport schemas in api/ and policy types in routing/. Introduce feature modules only as needed. Validate environment configuration and exclude secrets from Git. Exercise redaction on validation and error paths.
4. Review [ADR 0001](../adr/0001-persistence.md). **Wait for explicit database approval before writing any database code.** Independent non-database work may continue. After approval add db/, migrations/ and real Postgres tests under tests/integration/. Keep feature tables with their owning phases.
5. Add Dockerfile, compose.yaml, .env.example and a GitHub Actions workflow. Keep local inference optional for startup. Start with a lightweight services profile and measure memory before enabling additional services. No cloud deployment.
6. Document setup and troubleshooting. Record actual command results, limitations and approvals in a phase report. Owner reviews and merges. No Phase 1 work before sign-off.

## Verification plan

- Use uv sync --locked, uv run ruff check ., uv run ruff format --check ., uv run mypy src and uv run pytest. Build the image and start Compose from a clean checkout.
- Verify liveness separately from readiness. Simulate missing configuration, database loss and restart. Confirm clean shutdown and successful migration from an empty database.
- Check malformed parameters, unsupported streaming, unknown policies and sanitized errors. Keep mock and live tests separate. Standard CI must work without provider secrets.
- For moderate concurrency, establish an offline baseline with the mock in Phase 1. Measure gateway overhead separately from inference. Set targets after measurement.

No implementation tests have run at this planning stage.
