# Troubleshooting

- **Migration exits with an error.** Inspect `docker compose logs migrate` locally. Check that the original password for the named volume is still present. Do not publish credentials or delete volumes to fix a login issue.
- **Liveness succeeds and readiness fails.** Check `docker compose ps -a` and the database status. After a database restart, repeat readiness. If a revision is missing, stop the API and use `docker compose run --rm migrate` before restarting it. Avoid concurrent migration runners.
- **Port conflict.** Set API_PORT to an available port in .env and restart the deployment.
- **Unknown certificate issuer in a managed environment.** Use your trusted PEM bundle with BuildKit via `docker build --secret id=ca,src=/path/to/bundle.pem -t llm-gateway:local .`, then start Compose with --no-build. TLS verification stays enabled.
- **Chat returns 404.** Review /contract/openapi.json for planned schemas. No chat handler runs in Phase 0.
