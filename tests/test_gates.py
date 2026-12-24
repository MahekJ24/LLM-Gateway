import json
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import pytest

from llm_gateway.config import Settings
from llm_gateway.main import create_app
from llm_gateway.management import create_owner


def sample(run: str, passed: bool = True) -> dict[str, Any]:
    return {
        "id": run,
        "status": "completed",
        "dataset_id": "abc",
        "version": 1,
        "models": ["mock/echo"],
        "total": 1,
        "results": [
            {
                "run_id": run,
                "model_id": "mock/echo",
                "case_id": "example",
                "evaluator": "exact",
                "threshold": 0.8,
                "elapsed_ms": 100,
                "estimated_usd": "0.10",
                "score": float(passed),
                "passed": passed,
                "error": None,
            }
        ],
    }


def test_regression_and_thresholds() -> None:
    from llm_gateway.gates import Policy, evaluate

    baseline = sample("a")
    candidate = sample("b")
    assert evaluate(baseline, candidate, Policy())["passed"]
    assert not evaluate(baseline, sample("b", False), Policy())["passed"]
    policy = Policy(max_p95_increase=0.2, max_cost_increase=0.1, min_pass_rate=1)
    item = candidate["results"][0]
    item.update(elapsed_ms=120, estimated_usd="0.11")
    assert evaluate(baseline, candidate, policy)["passed"]
    item.update(elapsed_ms=121, estimated_usd="0.12")
    assert not evaluate(baseline, candidate, policy)["passed"]
    item.update(elapsed_ms=100, estimated_usd=None)
    assert not evaluate(baseline, candidate, policy)["passed"]
    with pytest.raises(ValueError):
        Policy(min_pass_rate=1.1)


def test_cli_regression(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    from llm_gateway.gate_cli import compare

    paths = [tmp_path / x for x in ("baseline.json", "candidate.json", "policy.json")]
    paths[0].write_text(json.dumps(sample("a")))
    paths[2].write_text('{"min_pass_rate":1}')
    for value, code in [(False, 1), (True, 0)]:
        paths[1].write_text(json.dumps(sample("b", value)))
        assert compare(*paths) == code
        assert json.loads(capsys.readouterr().out)["passed"] is value
    paths[2].write_text('{"min_pass_rate":1,"min_pass_rate":0}')
    assert compare(*paths) == 2


def test_ci_and_console() -> None:
    assert "gate_cli" in Path(".github/workflows/ci.yml").read_text()
    assert "Pin baseline" in Path("src/llm_gateway/console/owner.js").read_text()


async def test_baseline_history(db_url: str) -> None:
    app = create_app(Settings(database_url=db_url))
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as c,
    ):

        async def login() -> str:
            secret = await create_owner(
                app.state.sessions, uuid4().hex + "@example.org", "lab"
            )
            c.headers["Authorization"] = (
                "Bearer "
                + (await c.post("/manage/login", json={"secret": secret})).json()[
                    "token"
                ]
            )
            return "/manage/apps/" + str(
                (
                    await c.post(
                        "/manage/apps", json={"name": "demo", "models": ["mock/echo"]}
                    )
                ).json()["id"]
            )

        root = await login()
        data = {
            "name": "checks",
            "cases": [
                {"id": "x", "prompt": "hi", "expected": "hello", "evaluator": "exact"}
            ],
        }
        dataset = (await c.post(root + "/datasets", json=data)).json()["id"]

        async def run() -> str:
            return str(
                (
                    await c.post(
                        root + "/runs",
                        json={"dataset_id": dataset, "models": ["mock/echo"]},
                    )
                ).json()["id"]
            )

        first = await run()
        body = {"baseline_id": first, "policy": {"min_pass_rate": 1}}
        assert (await c.put(root + "/baseline", json=body)).status_code == 200
        second = await run()
        url = root + "/runs/" + second
        gate = (await c.get(url)).json()["gate"]
        assert not gate["passed"] and gate["baseline_id"] == first
        assert (
            await c.put(root + "/baseline", json={"baseline_id": second, "policy": {}})
        ).status_code == 200
        assert (await c.get(url)).json()["gate"] == gate
        third = await run()
        assert (await c.get(root + "/runs/" + third)).json()["gate"]["passed"]
        foreign = await login()
        for path in (foreign, root):
            assert (await c.put(path + "/baseline", json=body)).status_code == 404
        assert (await c.get(url)).status_code == 404


def test_boundary_and_provenance() -> None:
    from llm_gateway.gates import Policy, evaluate

    a, b = sample("a"), sample("b")
    for run, passes in [(a, 5), (b, 2)]:
        run["total"] = 6
        run["results"] = [
            {
                **run["results"][0],
                "case_id": str(i),
                "passed": i < passes,
                "score": float(i < passes),
            }
            for i in range(6)
        ]
    p = Policy(max_pass_drop=0.5, max_case_regressions=3)
    assert evaluate(a, b, p)["passed"]
    del b["results"][0]["run_id"]
    with pytest.raises(ValueError):
        evaluate(a, b, p)
