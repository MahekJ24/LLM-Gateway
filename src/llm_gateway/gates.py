"""Compare complete per-case evidence. Ignore precomputed aggregates and private fields."""

from decimal import Decimal, InvalidOperation
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from .contracts import Name, Wire

Rate = Annotated[float, Field(ge=0, le=1)]
Limit = Annotated[float, Field(ge=0, le=1e12)]


class Policy(Wire):
    min_pass_rate: Rate = 0
    max_pass_drop: Rate = 0
    max_error_rate: Rate = 0
    max_case_regressions: int = Field(default=0, ge=0, le=100)
    max_p95_ms: Limit | None = None
    max_p95_increase: Limit | None = None
    max_cost_usd: Limit | None = None
    max_cost_increase: Limit | None = None


class Evidence(BaseModel):
    model_config = ConfigDict(
        strict=True, allow_inf_nan=False, hide_input_in_errors=True
    )


class Item(Evidence):
    model_id: str
    case_id: Name
    evaluator: Literal[
        "exact", "contains", "prefix", "json", "schema", "reference", "similarity"
    ]
    threshold: float = Field(gt=0, le=1)
    elapsed_ms: Limit
    passed: bool
    score: Rate | None
    error: str | None
    estimated_usd: Decimal | None = None
    run_id: str

    @field_validator("estimated_usd", mode="before")
    @classmethod
    def price(cls, v: object) -> Decimal | None:
        if v is None:
            return None
        try:
            d = Decimal(str(v))
            if (
                not d.is_finite()
                or d < 0
                or d > Decimal("1e32")
                or int(d.as_tuple().exponent) < -30
            ):
                raise ValueError
            return d
        except InvalidOperation:
            raise ValueError from None


class Report(Evidence):
    id: Name
    dataset_id: Name
    version: int = Field(ge=1)
    models: list[
        Annotated[
            str,
            Field(pattern=r"^(mock|ollama|gemini)/[a-zA-Z0-9_.:-]+$", max_length=256),
        ]
    ] = Field(min_length=1, max_length=6)
    total: int = Field(gt=0, le=100)
    status: Literal["completed"]
    results: list[Item] = Field(min_length=1, max_length=600)


def validated(raw: dict[str, Any]) -> Report:
    try:
        r = Report.model_validate(raw)
    except ValueError:
        raise ValueError("invalid_report") from None
    cells = set()
    criteria: dict[str, tuple[str, float]] = {}
    for x in r.results:
        cell = (x.model_id, x.case_id)
        rule = (x.evaluator, x.threshold)
        if (
            x.model_id not in r.models
            or cell in cells
            or criteria.setdefault(x.case_id, rule) != rule
            or x.run_id != r.id
            or (x.score is None) != (x.error is not None)
            or x.passed != (x.score is not None and x.score >= x.threshold)
        ):
            raise ValueError("invalid_result")
        cells.add(cell)
    if (
        len(set(r.models)) != len(r.models)
        or len(criteria) != r.total
        or len(cells) != r.total * len(r.models)
    ):
        raise ValueError("incomplete_report")
    return r


def metrics(rows: dict[str, Item]) -> dict[str, Any]:
    times = sorted(x.elapsed_ms for x in rows.values())
    n = len(times)
    costs = [x.estimated_usd for x in rows.values() if x.estimated_usd is not None]
    return {
        "pass_rate": sum(x.passed for x in rows.values()) / n,
        "error_rate": sum(x.error is not None for x in rows.values()) / n,
        "p95_ms": times[(95 * n - 1) // 100],
        "cost_usd": str(sum(costs)) if len(costs) == n else None,
    }


def evaluate(
    baseline: dict[str, Any], candidate: dict[str, Any], policy: Policy
) -> dict[str, Any]:
    a, b = validated(baseline), validated(candidate)
    if (
        a.id == b.id
        or a.dataset_id != b.dataset_id
        or a.version != b.version
        or set(a.models) != set(b.models)
    ):
        raise ValueError("incompatible_runs")
    results = []
    for model in sorted(a.models):
        old, new = (
            {x.case_id: x for x in r.results if x.model_id == model} for r in (a, b)
        )
        if old.keys() != new.keys() or any(
            (x.evaluator, x.threshold) != (new[k].evaluator, new[k].threshold)
            for k, x in old.items()
        ):
            raise ValueError("incompatible_cases")
        before, after = metrics(old), metrics(new)
        losses = sum(x.passed and not new[k].passed for k, x in old.items())
        reasons = []
        if after["pass_rate"] < policy.min_pass_rate:
            reasons.append("min_pass_rate")
        if (
            sum(x.passed for x in old.values()) - sum(x.passed for x in new.values())
            > Decimal(str(policy.max_pass_drop)) * a.total
        ):
            reasons.append("max_pass_drop")
        if after["error_rate"] > policy.max_error_rate:
            reasons.append("max_error_rate")
        if losses > policy.max_case_regressions:
            reasons.append("max_case_regressions")
        for metric, absolute, growth in [
            ("cost_usd", policy.max_cost_usd, policy.max_cost_increase),
            ("p95_ms", policy.max_p95_ms, policy.max_p95_increase),
        ]:
            if absolute is None and growth is None:
                continue
            if after[metric] is None or (growth is not None and before[metric] is None):
                reasons.append("missing_" + metric)
                continue
            actual = Decimal(str(after[metric]))
            if absolute is not None and actual > Decimal(str(absolute)):
                reasons.append("max_" + metric)
            if growth is not None and actual > Decimal(str(before[metric])) * (
                1 + Decimal(str(growth))
            ):
                reasons.append("max_" + metric.split("_")[0] + "_increase")
        results.append(
            {
                "model": model,
                "baseline": before,
                "candidate": after,
                "case_regressions": losses,
                "violations": reasons,
            }
        )
    return {
        "passed": all(not r["violations"] for r in results),
        "baseline_id": a.id,
        "candidate_id": b.id,
        "policy": policy.model_dump(),
        "models": results,
    }
