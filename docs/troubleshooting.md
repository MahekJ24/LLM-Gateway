# Troubleshooting

- **Migration exits with an error.** Inspect `docker compose logs migrate` locally. Check that the original password for the named volume is still present. Do not publish credentials or delete volumes to fix a login issue.
- **Liveness succeeds and readiness fails.** Check `docker compose ps -a` and the database status. After a database restart, repeat readiness. If a revision is missing, stop the API and use `docker compose run --rm migrate` before restarting it. Avoid concurrent migration runners.
- **Port conflict.** Set API_PORT to an available port in .env and restart the deployment.
- **Unknown certificate issuer in a managed environment.** Use your trusted PEM bundle with BuildKit via `docker build --secret id=ca,src=/path/to/bundle.pem -t llm-gateway:local .`, then start Compose with --no-build. TLS verification stays enabled.
- **401 or 403.** Verify key status, model grants, application privacy, provider allowlists and enabled flags. Keep secrets out of logs.
- **Ollama unavailable.** Check the listener in the gateway network namespace. For native Ollama follow [the host instructions](providers.md). Never point local-only inference at a remote service.
- **Accounting failure.** Do not automatically retry. Inspect the request ID. Run `docker compose exec -T api python -m llm_gateway.cli reconcile` to mark up to 500 pending requests older than ten minutes indeterminate. Repeat until zero. This does not recover an answer, confirm a charge or redispatch a request.
