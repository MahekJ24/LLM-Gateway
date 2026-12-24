# Phase 5 · Regression gates

Back up PostgreSQL, apply migration 0010_gates and restart the API. Gates use existing [Phase 4](phase-4.md) results without replaying prompts or calling a judge.

## Try it in Evals

1. Select an application with mock/echo. Add the echo sample and run it on mock/echo alone. The adapter passes two of three cases.
2. Expand **Baseline and thresholds**, set minimum pass rate to 1 and click **Pin baseline**.
3. Rerun the same version and models. The run completes and the gate fails on min_pass_rate. Inspect the comparison and download gate.json.
4. For a passing example, use [the offline contract](../../ci/benchmark.json), pin a successful run and rerun. Treat changing a production threshold as an explicit policy change.

An owner can pin any complete run. Verify the reference meets your quality expectations. Each version and exact model set has its own reference. Changing model order does not change the set. New combinations start ungated. A missing verdict, an expired run or a pending check never proves release readiness.

## Rules

All models must pass independently. Comparisons recompute measurements from per-case results. Distinct run IDs, the same dataset version, model and case coverage, evaluators and thresholds are required. A previously passing case becoming a failure counts even if a different case improves. Limits are inclusive.

| Field | Default | Interpretation |
| --- | --- | --- |
| min_pass_rate | 0 | Absolute fraction of cases passing |
| max_pass_drop | 0 | Absolute drop in pass rate, 0.05 means five percentage points |
| max_error_rate | 0 | Fraction with a gateway or provider error |
| max_case_regressions | 0 | Count of previously passing cases that now fail |
| max_p95_ms | disabled | Nearest-rank p95 latency ceiling in milliseconds |
| max_p95_increase | disabled | Relative p95 increase, 0.2 allows 20% |
| max_cost_usd | disabled | Per-model estimated USD ceiling for the full dataset |
| max_cost_increase | disabled | Relative estimated cost increase |

Missing required cost data fails the check. With a zero baseline, relative limits allow only zero. Avoid latency limits on noisy shared runners. Scores are judged against each case threshold. A numeric score change within the same pass band does not count as a newly failing case.

## Owner API

PUT /manage/apps/{aid}/baseline with an owner bearer session and the following body. GET /manage/apps/{aid}/baselines lists active pins.

```json
{"baseline_id":"replace_with_run_id","policy":{"min_pass_rate":0.95,"max_pass_drop":0.02,"max_error_rate":0,"max_case_regressions":1}}
```

Use the ordinary POST /manage/apps/{aid}/runs endpoint. The reference and policy are captured when a matching run is scheduled. Poll GET /manage/apps/{aid}/runs/{run_id}. A gated release requires status completed and gate.passed equal to true. Repinning never rewrites old verdicts. Inspect gate.models for numbers and violation codes. API calls recheck application ownership. The command below compares trusted local report downloads without database credentials or network calls.

```sh
PYTHONPATH=src uv run python -m llm_gateway.gate_cli compare baseline.json candidate.json ci/quality.json > gate.json
```

Exit 0 means pass, 1 means a threshold violation and 2 means invalid inputs or execution failure. Keep raw reports private. Only the verdict is intended as a CI artifact. Identifiers must be non-sensitive. Files are validated for consistency but have no cryptographic provenance. Protect approved reference files and policies with normal repository access controls.

## GitHub Actions

Push and pull request verification runs a deterministic mock contract after pytest and before the clean Compose deployment. Use a migrated disposable TEST_DATABASE_URL only. This command creates a fresh test owner, application, dataset and two runs.

```sh
PYTHONPATH=src uv run python -m llm_gateway.gate_cli mock ci/benchmark.json ci/quality.json > gate.json
```

Every case must pass against the checked-in expected answers. Both runs use the current checkout, so this checks the gateway contract and gate integration. For release-to-release comparisons, use the compare command with an approved historical report and a new candidate. No live provider calls or deployment secrets are required. A failing command stops downstream deployment checks. The workflow uploads the verdict for 14 days even on a threshold failure. Enforcing the verify job as a required merge check is a repository setting.
