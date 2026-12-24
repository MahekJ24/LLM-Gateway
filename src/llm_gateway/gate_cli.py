"""Exit 0 for pass, 1 for regression, 2 for invalid evidence or execution failure."""

import argparse
import asyncio
import json
import os
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx

from .gates import Policy, evaluate
from .gateway import unique_object


def read(path: Path) -> dict[str, Any]:
    payload = json.loads(path.read_bytes(), object_pairs_hook=unique_object)
    if not isinstance(payload, dict):
        raise TypeError
    return payload


def emit(result: dict[str, Any]) -> int:
    print(json.dumps(result, allow_nan=False))
    return 0 if result["passed"] is True else 1


def invalid() -> int:
    print('{"passed":false,"error":"invalid_evidence_or_execution"}')
    return 2


def compare(baseline: Path, candidate: Path, policy: Path) -> int:
    try:
        return emit(
            evaluate(
                read(baseline), read(candidate), Policy.model_validate(read(policy))
            )
        )
    except (TypeError, ValueError, OSError, ArithmeticError, RecursionError):
        return invalid()


async def mock(dataset: Path, policy: Path) -> dict[str, Any]:
    """Exercise the actual management, scoring and gateway paths in a disposable CI database."""
    from .config import Settings
    from .main import create_app
    from .management import create_owner
    from .scoring import Dataset

    data = Dataset.model_validate(read(dataset))
    limits = Policy.model_validate(read(policy))
    if data.allowed_providers != ["mock"] or limits.min_pass_rate != 1:
        raise ValueError
    app = create_app(Settings(database_url=os.environ["TEST_DATABASE_URL"]))
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as c,
    ):
        secret = await create_owner(
            app.state.sessions, uuid4().hex + "@ci.invalid", "Offline CI"
        )
        token = (
            (await c.post("/manage/login", json={"secret": secret}))
            .raise_for_status()
            .json()["token"]
        )
        c.headers["Authorization"] = "Bearer " + token
        models = ["mock/echo"]
        aid = (
            (await c.post("/manage/apps", json={"name": "contract", "models": models}))
            .raise_for_status()
            .json()["id"]
        )
        root = "/manage/apps/" + aid
        did = (
            (
                await c.post(
                    root + "/datasets",
                    json=data.model_dump(by_alias=True, exclude_none=True),
                )
            )
            .raise_for_status()
            .json()["id"]
        )

        async def run() -> str:
            result = await c.post(
                root + "/runs", json={"dataset_id": did, "models": models}
            )
            return str(result.raise_for_status().json()["id"])

        baseline = await run()
        (
            await c.put(
                root + "/baseline",
                json={"baseline_id": baseline, "policy": limits.model_dump()},
            )
        ).raise_for_status()
        candidate = await run()
        result = (await c.get(root + "/runs/" + candidate)).raise_for_status().json()
        if (
            result["status"] != "completed"
            or result["total"] != len(data.cases)
            or result["models"] != models
            or result["gate"]["baseline_id"] != baseline
        ):
            raise ValueError
        verdict: dict[str, Any] = result["gate"]
        return verdict


def main() -> int:
    parser = argparse.ArgumentParser()
    actions = parser.add_subparsers(dest="action", required=True)
    pair = actions.add_parser("compare")
    pair.add_argument("baseline", type=Path)
    pair.add_argument("candidate", type=Path)
    pair.add_argument("policy", type=Path)
    check = actions.add_parser("mock")
    check.add_argument("dataset", type=Path)
    check.add_argument("policy", type=Path)
    args = parser.parse_args()
    if args.action == "compare":
        return compare(args.baseline, args.candidate, args.policy)
    try:
        return emit(asyncio.run(mock(args.dataset, args.policy)))
    except Exception:  # noqa: BLE001 - no response bodies or credentials in CI artifacts
        return invalid()


if __name__ == "__main__":
    raise SystemExit(main())
