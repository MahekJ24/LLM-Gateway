FROM python:3.13-slim
COPY --from=ghcr.io/astral-sh/uv:0.13.9 /uv /usr/local/bin/uv
WORKDIR /app
COPY pyproject.toml uv.lock .python-version ./
RUN --mount=type=secret,id=ca,target=/run/secrets/ca if [ -f /run/secrets/ca ]; then export SSL_CERT_FILE=/run/secrets/ca; fi && uv sync --locked --no-dev
ENV PATH="/app/.venv/bin:$PATH" PYTHONPATH=/app/src PYTHONDONTWRITEBYTECODE=1
COPY alembic.ini ./
COPY migrations migrations
COPY src src
RUN chmod -R a+rX src migrations && chmod a+r alembic.ini pyproject.toml
USER 65532
CMD ["uvicorn", "llm_gateway.main:create_app", "--factory", "--no-access-log", "--host", "0.0.0.0", "--port", "8000"]
