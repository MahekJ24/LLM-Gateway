import asyncio
from pathlib import Path
from uuid import uuid4

import httpx
import pytest

from llm_gateway.config import Settings
from llm_gateway.contracts import ChatRequest
from llm_gateway.main import create_app
from llm_gateway.management import create_owner


def test_scoring() -> None:
    from llm_gateway.scoring import Case, score

    def grade(kind: str, want: str, actual: str) -> float:
        return score(
            Case.model_validate(
                {"id": "c", "prompt": "test", "expected": want, "evaluator": kind}
            ),
            actual,
        )

    assert grade("exact", "Hello", "hello") == 0
    assert grade("reference", " A B ", "a  b") == 1
    assert grade("similarity", "a b", "b c") == pytest.approx(1 / 3)
    assert grade("contains", "hi", "hi there") == 1
    assert grade("prefix", "hi", "a hi") == 0
    assert grade("json", "", "{}") == 1
    assert grade("json", "", '{"x":1,"x":2}') == 0
    assert grade("json", "", "NaN") == 0
    assert grade("json", "", "false") == 1


def test_console_evals() -> None:
    assert 'id="runEval"' in Path("src/llm_gateway/index.html").read_text()


async def test_version_compare(db_url: str) -> None:
    app = create_app(Settings(database_url=db_url))
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as c,
    ):
        secret = await create_owner(
            app.state.sessions, uuid4().hex + "@test.net", "lab"
        )
        c.headers["Authorization"] = (
            "Bearer "
            + (await c.post("/manage/login", json={"secret": secret})).json()["token"]
        )
        aid = (
            await c.post("/manage/apps", json={"name": "test", "models": ["mock/echo"]})
        ).json()["id"]
        root = "/manage/apps/" + aid
        ds = root + "/datasets"
        body = {
            "name": "demo",
            "cases": [
                {
                    "id": "x",
                    "prompt": " hello ",
                    "expected": " hello ",
                    "evaluator": "exact",
                },
                {"id": "y", "prompt": "no", "expected": "yes", "evaluator": "exact"},
            ],
        }
        first = (await c.post(ds, json=body)).json()
        assert first["version"] == 1
        data = await c.get(ds + "/" + first["id"] + "/export?format=jsonl")
        assert data.status_code == 200
        assert (await c.post(ds, json={"jsonl": data.text})).json()["version"] == 2
        assert (await c.post(ds, json={"jsonl": data.text + "{}"})).is_error
        run = (
            await c.post(
                root + "/runs",
                json={"dataset_id": first["id"], "models": ["mock/echo"]},
            )
        ).json()
        for _ in range(100):
            report = (await c.get(root + "/runs/" + run["id"])).json()
            if report["status"] != "running":
                break
            await asyncio.sleep(0.02)
        assert report["status"] == "completed"
        assert report["comparison"][0]["pass_rate"] == 0.5
        assert len(report["results"]) == 2
        assert (await c.get(root + "/runs")).json()[0]["id"] == run["id"]


async def test_model_comparison_and_retention(
    db_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sqlalchemy import text

    from llm_gateway import providers, registry

    async def fake(
        model: str, request: ChatRequest, client: object, settings: object
    ) -> providers.Completion:
        if "error" in request.messages[0].content:
            raise providers.ProviderFailure("provider_unavailable", 503)
        return providers.Completion("answer", 8, 3)

    monkeypatch.setitem(providers.ADAPTERS, "ollama", fake)
    app = create_app(Settings(database_url=db_url))
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as c,
    ):
        alias = uuid4().hex
        await registry.register(app.state.sessions, "ollama", alias, alias)
        models = ["mock/echo", "ollama/" + alias]
        secret = await create_owner(
            app.state.sessions, uuid4().hex + "@test.net", "lab", tuple(models)
        )
        c.headers["Authorization"] = (
            "Bearer "
            + (await c.post("/manage/login", json={"secret": secret})).json()["token"]
        )
        aid = (
            await c.post(
                "/manage/apps",
                json={"name": "pair", "models": models, "cross_provider": True},
            )
        ).json()["id"]
        root = "/manage/apps/" + aid
        cases = [
            {"id": name, "prompt": name, "expected": "answer", "evaluator": "exact"}
            for name in ["question", "error"]
        ]
        did = (
            await c.post(root + "/datasets", json={"name": "qa", "cases": cases})
        ).json()["id"]
        run = (
            await c.post(root + "/runs", json={"dataset_id": did, "models": models})
        ).json()["id"]
        url = root + "/runs/" + run
        report = (await c.get(url)).json()
        assert report["status"] == "completed"
        mock, local = report["comparison"]
        assert mock["quality_failures"] == 2 and local["quality_failures"] == 0
        assert mock["pass_rate"] == 0 and mock["errors"] == 0
        assert local["pass_rate"] == 0.5 and local["errors"] == 1
        row = next(r for r in report["results"] if r["passed"])
        assert row["input_tokens"] == 8
        async with app.state.sessions.begin() as s:
            await s.execute(
                text("DELETE FROM operational.request_attempts WHERE request_id=:id"),
                {"id": row["request_id"]},
            )
        assert (await c.get(url)).json() == report


def test_schema_round_trip() -> None:
    import json

    from llm_gateway.evaluation import decode
    from llm_gateway.gateway import unique_object
    from llm_gateway.scoring import Dataset, score

    item = {
        "id": "structure",
        "prompt": "Return a flag",
        "evaluator": "schema",
        "response_format": {
            "type": "json_schema",
            "json_schema": {
                "name": "flag",
                "strict": True,
                "schema": {
                    "type": "object",
                    "required": ["ok"],
                    "properties": {"ok": {"type": "boolean"}},
                    "additionalProperties": False,
                },
            },
        },
    }
    data = Dataset.model_validate({"name": "structured", "cases": [item]})
    copy = decode('{"name":"structured"}\n' + json.dumps(item))
    assert copy == data
    assert score(copy.cases[0], '{"ok":false}') == 1
    assert score(copy.cases[0], '{"ok":0}') == 0
    assert score(copy.cases[0], '{"ok":true,"extra":1}') == 0
    with pytest.raises(ValueError):
        json.loads(
            '{"allowed_providers":["gemini"],"allowed_providers":["ollama"]}',
            object_pairs_hook=unique_object,
        )
