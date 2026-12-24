from typing import Any
from uuid import uuid4

import pytest

from llm_gateway.evaluation import summarize


def report(dataset: str) -> dict[str, Any]:
    run = uuid4().hex
    model = "mock/echo"
    results: list[dict[str, Any]] = [
        {
            "run_id": run,
            "model_id": model,
            "case_id": case,
            "request_id": uuid4().hex,
            "evaluator": "exact",
            "threshold": 0.8,
            "score": 1.0,
            "passed": True,
            "error": None,
            "elapsed_ms": 12.0,
            "input_tokens": 8,
            "output_tokens": 4,
            "estimated_usd": 0.00001,
        }
        for case in ("first", "second")
    ]
    return {
        "id": run,
        "dataset_id": dataset,
        "name": "benchmark",
        "version": 1,
        "models": [model],
        "created_at": "2026-01-01T00:00:00Z",
        "finished_at": "2026-01-01T00:01:00Z",
        "total": 2,
        "status": "completed",
        "results": results,
        "comparison": [summarize(model, results)],
    }


def test_clean_gate() -> None:
    from llm_gateway.gates import Policy, evaluate

    dataset = uuid4().hex
    assert evaluate(report(dataset), report(dataset), Policy())["passed"] is True


@pytest.mark.parametrize(
    "change",
    [
        "dataset",
        "version",
        "same_run",
        "unfinished",
        "empty",
        "missing",
        "duplicate",
        "model",
        "case",
        "threshold",
        "evaluator",
        "score",
        "latency",
        "malformed",
    ],
)
def test_incompatible_reports(change: str) -> None:
    from llm_gateway.gates import Policy, evaluate

    dataset = uuid4().hex
    baseline, candidate = report(dataset), report(dataset)
    rows = candidate["results"]
    if change == "dataset":
        candidate["dataset_id"] = uuid4().hex
    elif change == "version":
        candidate["version"] = 2
    elif change == "same_run":
        candidate = baseline
    elif change == "unfinished":
        candidate["status"] = "running"
    elif change == "empty":
        rows.clear()
    elif change == "missing":
        rows.pop()
    elif change == "duplicate":
        rows[1] = rows[0].copy()
    elif change == "model":
        rows[0]["model_id"] = "ollama/other"
    elif change == "case":
        rows[1]["case_id"] = "different"
    elif change == "threshold":
        rows[0]["threshold"] = 0.6
    elif change == "evaluator":
        rows[0]["evaluator"] = "prefix"
    elif change == "score":
        rows[0]["score"] = None
    elif change == "latency":
        del rows[0]["elapsed_ms"]
    elif change == "malformed":
        candidate = {}
    try:
        result = evaluate(baseline, candidate, Policy())
    except ValueError:
        return
    assert result["passed"] is False


def test_report_content_not_echoed() -> None:
    from llm_gateway.gates import Policy, evaluate

    dataset = uuid4().hex
    baseline, candidate = report(dataset), report(dataset)
    private = uuid4().hex
    candidate["results"][0].update(
        prompt=private, expected=private, metadata={"comment": private}
    )
    baseline["metadata"] = {"private": private}
    try:
        result = evaluate(baseline, candidate, Policy())
    except ValueError as exc:
        assert private not in str(exc)
    else:
        assert private not in str(result)


@pytest.mark.parametrize("value", [float("nan"), float("inf"), -1.0, True])
def test_bad_measurements(value: float) -> None:
    from llm_gateway.gates import Policy, evaluate

    dataset = uuid4().hex
    baseline, candidate = report(dataset), report(dataset)
    candidate["results"][0]["elapsed_ms"] = value
    try:
        result = evaluate(baseline, candidate, Policy())
    except ValueError:
        return
    assert result["passed"] is False


def test_stale_comparison_does_not_mask_failure() -> None:
    from llm_gateway.gates import Policy, evaluate

    dataset = uuid4().hex
    baseline, candidate = report(dataset), report(dataset)
    for row in candidate["results"]:
        row.update(score=0.0, passed=False)
    try:
        result = evaluate(baseline, candidate, Policy())
    except ValueError:
        return
    assert result["passed"] is False


@pytest.mark.parametrize("missing_baseline", [True, False])
def test_unknown_cost_cannot_pass_growth_gate(missing_baseline: bool) -> None:
    from llm_gateway.gates import Policy, evaluate

    dataset = uuid4().hex
    baseline, candidate = report(dataset), report(dataset)
    incomplete = baseline if missing_baseline else candidate
    incomplete["results"][0]["estimated_usd"] = None
    gate = evaluate(baseline, candidate, Policy(max_cost_increase=0.25))
    assert gate["passed"] is False
