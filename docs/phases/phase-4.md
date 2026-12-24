# Phase 4 · Model evaluation

Back up PostgreSQL and migrate to 0009_evaluation. [Create an owner and application](phase-3.5.md), assign mock/echo and optionally [an approved Ollama model](phase-3.6.md). In **Evals**, add the echo sample or import [arithmetic.json](../../examples/arithmetic.json), choose models, then run the benchmark. Open Case results or download the report. Compare only equivalent versions and settings. A short echo sample tests the plumbing and favors an echo adapter.

## Data and access

Dataset uploads deliberately persist prompts, references, tags, schemas and metadata in PostgreSQL until explicit administrative removal. The operator and backups can read them. Use only material you are authorized to store and export. Use opaque case IDs and non-sensitive dataset names because reports include them. Only the owning application's workspace owner may read or export datasets. Application API keys cannot manage runs.

The default provider list is mock and ollama. Applications can restrict it further. Sending test prompts and response schemas to Gemini requires including gemini in the dataset, enabling it for the application and confirming the run. Cloud transit for connector models still applies. No external scoring services are used. Reference answers and metadata stay on the gateway. The runner never selects auto or substitutes a fallback model. Normal provider retry and accounting rules apply. Preflight checks every model and case before starting. The gateway repeats authorization at inference.

## API

Use an owner session bearer token from POST /manage/login. All paths below are relative to /manage/apps/{application_id}. The same endpoints work through /docs without the console.

| Method and path | Purpose |
| --- | --- |
| POST /datasets | Send the JSON example directly or wrap JSONL text in a jsonl field. Receive id and version. |
| GET /datasets | List version IDs, case counts and providers. |
| GET /datasets/{id}/export?format=jsonl | Download a version. Omit the query for JSON. |
| POST /runs | Send the dataset ID and canonical model IDs. Receive the run ID. |
| GET /runs | List the latest 100 runs. |
| GET /runs/{id} | Poll for status, per-model comparison and case results. |

Example run body for a mock-only test

```json
{"dataset_id":"replace-with-version-id","models":["mock/echo"],"confirm_hosted":false}
```

JSONL uses a metadata header followed by one case per line. Each import of the same application and name creates a new immutable version. JSON and JSONL exports can be re-imported as new versions.

```jsonl
{"name":"Echo","allowed_providers":["mock"]}
{"id":"first","prompt":"Hello","expected":"Hello","evaluator":"exact"}
```

Cases accept optional tags, string metadata, task, threshold and response_format using the gateway's strict JSON Schema subset.

| Evaluator | Scoring rule |
| --- | --- |
| exact | Identical strings including whitespace |
| reference | Case-folded equality after splitting on whitespace |
| contains | Case-insensitive substring |
| prefix | Case-sensitive prefix |
| similarity | Jaccard overlap of unique case-folded whitespace tokens |
| json | Valid JSON including scalar values, rejecting duplicate keys and nonfinite constants |
| schema | Require response_format and check the closed object schema |

Scores range from 0 to 1. Passing requires meeting the case threshold, default 0.8. JSON validity says nothing about factual accuracy. Provider and gateway errors have no score and count against overall pass rate. Quality failures count returned answers below threshold. Check completion rates and case counts before interpreting any result. Incomplete runs summarize only recorded cases. Mean and nearest-rank p95 include request processing and scoring. Throughput estimates serial requests per second using summed execution time. Missing usage or pricing stays unknown. The request explorer includes evaluation_run_id.

## Execution limits

The independent asynchronous runner lives in the API process so it can reuse the live device registry. Runs execute serially within an application, interleaving models by case. One active run per application, at most 100 cases, six models and 1 MiB of normalized JSON. Temperature is zero and output is capped at 256 tokens. Model names may change underneath a deployment. Pin model versions externally for reproducible measurements.

The runner uses a temporary application key and a five-minute deadline. Completed means execution finished, even when individual calls failed. An interrupted process leaves partial results and the run appears expired after six minutes. No durable queue or automatic replay. Review usage before resubmitting. Per-case snapshots preserve scores, thresholds, timings, usage and cost beyond operational cleanup. Raw model replies are discarded. CI quality gates and baseline comparison are Phase 5.
