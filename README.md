# LLM Gateway

[Phase 6.7 activity and audit guide](docs/phases/phase-6.7.md)

[Phase 6.6 provider budgets](docs/phases/phase-6.6.md)

[Phase 6.5 traffic controls](docs/phases/phase-6.5.md)

[Phase 6.4 application key guide](docs/phases/phase-6.4.md)

[Phase 6.3 Gemini credential guide](docs/phases/phase-6.3.md)

[Phase 6.2 workspace and access guide](docs/phases/phase-6.2.md)

[Phase 6.1 invite-only sign-in and account recovery](docs/phases/phase-6.1.md) · [Phase 6 decisions and checklist](docs/adr/0005-phase-6.md)

[Phase 5 regression gates and CI guide](docs/phases/phase-5.md)

[Phase 4 model evaluation and dataset guide](docs/phases/phase-4.md)

[Phase 3.6 outbound Ollama connector](docs/phases/phase-3.6.md) · [Architecture decisions](docs/adr/0004-workspaces-and-devices.md)

[Phase 3.5 owner console and application onboarding](docs/phases/phase-3.5.md) are available on this branch.

[Phase 3 usage reports and local monitoring](docs/phases/phase-3.md) are available on this branch.
Self-hosted LLM infrastructure. Phase 2 adds [opt-in ordered routing and fallback](docs/phases/phase-2.md) to authenticated manual chat, model aliases, policy enforcement and request history. Start with the built-in deterministic mock. See [provider setup](docs/providers.md) for local Ollama and hosted Gemini.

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
| /contract/openapi.json | Live OpenAPI document including chat |
| /metrics | Process-local Prometheus HTTP counters by status |

Keep the default loopback binding. Diagnostic endpoints are unauthenticated for local development. Do not expose this deployment publicly. Chat requires a gateway bearer key.

## Send a local request

Use a unique application name for each issuance. Capture the key privately, keep shell tracing disabled and supply the header through stdin so the secret stays out of process arguments.

```sh
KEY=$(docker compose exec -T api python -m llm_gateway.cli issue "demo-$(openssl rand -hex 6)" demo)
printf 'Authorization: Bearer %s\n' "$KEY" | curl -fsS -H @- \
  -H 'Content-Type: application/json' http://localhost:3000/v1/chat/completions \
  -d '{"model":"demo","messages":[{"role":"user","content":"Gateway check"}]}'
printf '%s\n' "$KEY" | docker compose exec -T api python -m llm_gateway.cli history
printf '%s\n' "$KEY" | docker compose exec -T api python -m llm_gateway.cli revoke
unset KEY
```

The mock echoes the final text message. History shows up to 20 recent metadata records for the authenticated application. Revocation immediately blocks subsequent requests. Consult the [API contract](docs/api/chat.md) for structured output.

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

[Phase report](docs/phases/phase-1-report.md) · [Troubleshooting](docs/troubleshooting.md) · [API](docs/api/chat.md) · [Architecture](docs/architecture/overview.md) · [Persistence](docs/adr/0001-persistence.md) · [Tooling](docs/adr/0002-foundation.md) · [Roadmap](docs/ROADMAP.md) · [Specification](docs/MASTER_SPEC.md) · [Learning topics](docs/LEARNING.md)
