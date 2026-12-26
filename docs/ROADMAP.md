# Delivery roadmap

[Phase 6.7 activity and audit history](phases/phase-6.7.md) are available on the phase branch.

[Phase 6.6 provider budgets](phases/phase-6.6.md) are available on the phase branch.

[Phase 6.5 traffic controls](phases/phase-6.5.md) are available on the phase branch.

[Phase 6.4 application keys](phases/phase-6.4.md) are available on the phase branch.

[Phase 6.3 workspace credentials](phases/phase-6.3.md) are available on the phase branch.

[Phase 6.2 workspaces and roles](phases/phase-6.2.md) are available on the phase branch.

Phase 6 begins with [invite-only identity](phases/phase-6.1.md). Follow the [approved 6.1–6.9 checklist](adr/0005-phase-6.md). Each row depends on the preceding phase. Close each phase with test evidence, updated documentation, known limitations and owner approval.

| Phase | Build in order | Evidence for review |
| --- | --- | --- |
| 0 | Contract, tooling, configuration, database review, migrations, Compose and CI | Reproduce startup, migration and tests from a clean checkout |
| 1 | Mock, registry, hashed keys, privacy checks, manual routing, JSON Schema enforcement, Ollama, Gemini, history | Verify both real adapters separately and trace one request across API and Postgres |
| 2 | Failure classification, deadlines, retries, rules, fallback and breakers | Reproduce recovery with a fake clock and prove blocked destinations receive no traffic |
| 3 | Usage, estimated costs, explorer, Prometheus and Grafana | Reconcile attempts with totals and distinguish unknown cost from zero |
| 3.5 | [Owner console](phases/phase-3.5.md), workspaces, applications, keys and policies | Verify isolation and key revocation |
| 3.6 | [Outbound devices](phases/phase-3.6.md), WSS, cloud transit consent and Ollama | Verify pairing, disconnects, permissions and real hardware before rollout |
| 4 | [Model evaluation](phases/phase-4.md), JSON/JSONL import and export, dataset storage, independent runner, scoring and reports | Compare two models on one dataset version and recover results from history |
| 5 | [Regression gates](phases/phase-5.md), baselines, thresholds, machine-readable reports and CI enforcement | Introduce a regression, observe failure, correct it and rerun |
| 6 | Protected admin API, dashboard, application controls, rotation, policies, limits, budgets and audit | Manage two isolated applications, verify enforcement and repeat all MVP checks |

Release v1.0 after Phase 6 and [acceptance review](MASTER_SPEC.md). Revisit streaming after stabilization. Managed cloud deployment, device-local data residency and adaptive routing remain outside this release.
