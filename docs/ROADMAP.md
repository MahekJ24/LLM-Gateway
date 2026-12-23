# Delivery roadmap

Phase 2 is implemented and verified. Phase 3 observability and usage accounting are in progress. Each row depends on the preceding phase. Close each phase with test evidence, updated documentation, known limitations and owner approval.

| Phase | Build in order | Evidence for review |
| --- | --- | --- |
| 0 | Contract, tooling, configuration, database review, migrations, Compose and CI | Reproduce startup, migration and tests from a clean checkout |
| 1 | Mock, registry, hashed keys, privacy checks, manual routing, JSON Schema enforcement, Ollama, Gemini, history | Verify both real adapters separately and trace one request across API and Postgres |
| 2 | Failure classification, deadlines, retries, rules, fallback and breakers | Reproduce recovery with a fake clock and prove blocked destinations receive no traffic |
| 3 | Usage, estimated costs, explorer, Prometheus and Grafana | Reconcile attempts with totals and distinguish unknown cost from zero |
| 4 | JSON/JSONL import and export, dataset storage, independent runner, scoring and reports | Compare two models on one dataset version and recover results from history |
| 5 | Baselines, thresholds, machine-readable reports and CI enforcement | Introduce a regression, observe failure, correct it and rerun |
| 6 | Protected admin API, dashboard, application controls, rotation, policies, limits, budgets and audit | Manage two isolated applications, verify enforcement and repeat all MVP checks |

Release v1.0 after Phase 6 and [acceptance review](MASTER_SPEC.md). Revisit streaming after stabilization. Cloud deployment, private remote trust and adaptive routing remain outside this release.
