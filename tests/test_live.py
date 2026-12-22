"""Opt-in provider smoke tests. Never dump prompts, credentials or answers."""

import os
from uuid import uuid4

import pytest
from httpx import AsyncClient

from llm_gateway.config import Settings
from llm_gateway.contracts import ChatRequest
from llm_gateway.providers import ProviderFailure, generate


@pytest.mark.parametrize("provider", ["ollama", "gemini"])
async def test_live_provider(provider: str) -> None:
    var = f"LIVE_{provider.upper()}_MODEL"
    model = os.getenv(var)
    if not model:
        pytest.skip(f"{var} is unset")
    config = Settings.model_validate(
        {
            "database_url": "postgresql+asyncpg://localhost/test",
            "ollama_url": os.getenv("OLLAMA_URL", "http://127.0.0.1:11434"),
            "gemini_api_key": os.getenv("GEMINI_API_KEY")
            if provider == "gemini"
            else None,
        }
    )
    if provider == "gemini" and not config.gemini_api_key:
        pytest.fail("Live Gemini requires GEMINI_API_KEY")
    request = ChatRequest.model_validate(
        {
            "model": f"{provider}/{model}",
            "messages": [{"role": "user", "content": f"{uuid4().int % 10} + 2 = ?"}],
            "max_tokens": 64,
            "temperature": 0.0,
        }
    )
    async with AsyncClient(
        trust_env=False, follow_redirects=False, timeout=90
    ) as client:
        try:
            result = await generate(provider, model, request, client, config)
        except ProviderFailure as exc:
            pytest.fail(f"Live {provider} failed with {exc.code}", pytrace=False)
    if not result.content.strip():
        pytest.fail("Empty live response", pytrace=False)
