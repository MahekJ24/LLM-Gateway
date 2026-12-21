# LLM Gateway

Self-hosted infrastructure for routing, operating and evaluating language models. Phase 0 provides a working FastAPI service and PostgreSQL foundation. Inference starts in Phase 1. No model or API key is required for these checks.

## Start locally

Install Docker with Compose v2 and start Docker Desktop. On a fresh checkout, run the following from the repository root. The generated password stays in the ignored .env file.

```sh
test -e .env || (umask 077 && printf 'POSTGRES_PASSWORD=%s\n' "$(openssl rand -hex 24)" > .env)
docker compose build api
docker compose up -d --no-build
docker compose ps -a
curl --fail --retry 15 --retry-delay 1 --retry-max-time 30 --retry-all-errors --max-time 6 http://localhost:3000/health/ready
```

Open [the live checks](http://localhost:3000) and press **Run checks**. Verify two fresh request IDs. The migration process should exit with code 0. The database uses a persistent volume. Stop with `docker compose down` and keep .env for the next startup. Rebuild after changes.

| Path | Behaviour |
| --- | --- |
| /health/live | API process is responding |
| /health/ready | 200 when PostgreSQL has the expected revision and schemas, otherwise 503 |
| /docs, /redoc, /openapi.json | Running routes. Swagger and ReDoc require browser access to their CDN assets |
| /contract/openapi.json | Proposed Chat Completions wire contract, separate from live routes |
| /metrics | Process-local Prometheus HTTP counters by status |

Keep the default loopback binding. Diagnostic endpoints are unauthenticated for local development. Do not expose this deployment publicly. The chat endpoint returns a structured 404 until Phase 1.

## Development

Use uv with Python 3.13. For a disposable test database set DATABASE_URL to a PostgreSQL SQLAlchemy URL using the postgresql+asyncpg driver. Use an isolated database with permission to create schemas. Never target a shared database for tests.

```sh
uv sync --locked
uv run ruff format --check
uv run ruff check
uv run mypy src tests
uv run pytest -q
# After setting DATABASE_URL for your disposable test instance
uv run alembic upgrade head
TEST_DATABASE_URL="$DATABASE_URL" uv run pytest -q
```

Database integration tests skip if TEST_DATABASE_URL is unset. CI uses a separate ephemeral Postgres service. To run the server outside Compose after migration, use `uv run uvicorn llm_gateway.main:create_app --factory --app-dir src --port 3000 --no-access-log`. Host commands read exported variables. Compose reads .env for variable substitution.

## Further reading

[Phase report](docs/phases/phase-0-report.md) · [Troubleshooting](docs/troubleshooting.md) · [API](docs/api/chat.md) · [Architecture](docs/architecture/overview.md) · [Persistence](docs/adr/0001-persistence.md) · [Tooling](docs/adr/0002-foundation.md) · [Roadmap](docs/ROADMAP.md) · [Specification](docs/MASTER_SPEC.md) · [Learning topics](docs/LEARNING.md)
