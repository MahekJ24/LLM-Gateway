# Operating the Phase 1 registry

For Compose, prefix operator commands below with `docker compose exec -T api python -m llm_gateway.cli`. For a host server use `PYTHONPATH=src uv run python -m llm_gateway.cli`. Only trusted operators should have shell access. Issue keys to a private terminal or capture in a shell variable. Never log the returned value. Read history and revoke by piping the key through stdin.

- `register ollama qwen2.5:0.5b qwen --context 2048` adds the alias qwen and qualified model ollama/qwen2.5:0.5b. Registration assumes structured support unless --text-only is set. Specify the actual configured context size.
- `issue assistant qwen demo` creates a new application with local-only permissions for these two models.
- `disable model qwen` and `enable model qwen` change availability. Use `disable provider ollama` to suspend every Ollama grant and `enable provider ollama` to restore it.
- `history` and `revoke` read one key on stdin. Each issue creates a new application. Rotation and multi-key management are Phase 6 work.

## Native Ollama on a Mac

The gateway accepts only an operator-controlled HTTP loopback listener. Compose loopback is inside the container. To use a native model, run both gateway and Ollama on the host, with only PostgreSQL in Docker. Use a trusted local installation, disable cloud inference on the daemon and use only locally downloaded weights. Disable request logging on downstream proxies. A loopback listener alone cannot verify the behaviour of another process.

Start with a fresh checkout and .env from the README, containing a locally generated hexadecimal password. Stop any existing Compose deployment first. In a separate terminal start Ollama with `OLLAMA_NO_CLOUD=1 ollama serve` after closing any existing Ollama process. Pull the model with `ollama pull qwen2.5:0.5b`. Then run these commands from the project.

```sh
docker compose -f compose.yaml -f compose.host.yaml up -d --wait db
export DATABASE_URL="postgresql+asyncpg://gateway:$(sed -n 's/^POSTGRES_PASSWORD=//p' .env)@127.0.0.1:55432/gateway"
uv sync --locked
uv run alembic upgrade head
export PYTHONPATH=src
uv run python -m llm_gateway.cli register ollama qwen2.5:0.5b qwen --context 2048
KEY=$(uv run python -m llm_gateway.cli issue assistant qwen demo)
uv run uvicorn llm_gateway.main:create_app --factory --port 3000 --no-access-log
```

Run the server in another terminal with the same exported variables if using KEY in the original shell. Use the README request with model qwen. Registration is one-time. The default Ollama port is 11434. OLLAMA_URL can override the loopback port.

## Gemini

Supply GEMINI_API_KEY privately in .env for Compose or as an exported variable on the host and restart the API. Register the exact model identifier enabled on your account using `register gemini MODEL_ID hosted --context LIMIT`. Replace MODEL_ID and LIMIT first. Provision explicitly with `issue hosted-test hosted --policy provider_restricted --provider gemini`. Only send authorized, non-sensitive data. Check current terms and quota before use. This integration has offline transport coverage. Live Gemini has not yet been verified.

## Optional checks

Set LIVE_OLLAMA_MODEL or LIVE_GEMINI_MODEL to a native identifier for a single provider. The latter requires GEMINI_API_KEY. Run `uv run pytest -q tests/test_live.py`. This sends a synthetic arithmetic input to the selected provider. Leave both model variables unset for offline CI.
