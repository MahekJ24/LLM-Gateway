FROM python:3.13-slim
WORKDIR /app
RUN --mount=type=bind,from=ghcr.io/astral-sh/uv:0.13.9,source=/uv,target=/usr/local/bin/uv \
    --mount=type=bind,target=/build \
    --mount=type=secret,id=ca,target=/run/secrets/ca \
    set -eu; \
    if [ -f /run/secrets/ca ]; then export SSL_CERT_FILE=/run/secrets/ca; fi; \
    cp -R /build/src /build/migrations /build/alembic.ini /build/pyproject.toml /build/uv.lock /build/.python-version .; \
    uv sync --locked --no-dev --no-cache; \
    chmod -R a+rX src migrations && chmod a+r alembic.ini pyproject.toml
ENV PATH="/app/.venv/bin:$PATH" PYTHONPATH=/app/src PYTHONDONTWRITEBYTECODE=1
USER 65532
CMD ["uvicorn", "llm_gateway.main:create_app", "--factory", "--ws", "websockets-sansio", "--ws-max-size", "1048576", "--no-access-log", "--host", "0.0.0.0", "--port", "8000"]
