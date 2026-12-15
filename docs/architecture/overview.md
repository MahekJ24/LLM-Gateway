# Proposed architecture

Use a modular Python application and a separate evaluation process. Sharing the request processor keeps policy decisions consistent. Separate processes still compete for connections and inference capacity, so bound evaluation concurrency.

Client → FastAPI authentication and validation → request processor → eligible models → deterministic selection → reliability checks → adapter → normalized response.

Before each provider call, verify the actual destination against the effective policy. A local alias pointing to a hosted endpoint must fail. Disallow unverified redirects. Check same-host connectivity across Docker networking before trusting it. Evaluation requests pass through the same checks with dataset restrictions added.

Postgres holds durable metadata. Prometheus receives bounded categories, never request IDs or content. The request explorer uses authorized database queries. Keep provider-native payloads inside adapters.

## Phase 2 verification matrix

| Scenario | Expected outcome |
| --- | --- |
| Explicit hosted model fails, both permissions granted, eligible local alternative | One permitted transition, recorded |
| Either permission absent for a named model | No substitution |
| Local-only outage with healthy hosted candidate | Zero hosted calls and structured failure |
| Disjoint allowlists or malformed policy | Deny before dispatch |
| Automatic routing with restricted provider set | Ignore cheaper ineligible candidates |
| Fallback lacks required JSON or context capacity | Block and record capability reason |
| Permanent provider credential error | Stop without retry |
| Restricted evaluation fails | No external content in network captures, logs, metrics or reports |

Use scripted transports and a fake clock. Verify attempt order, deadlines and refusal reasons as well as client results.
