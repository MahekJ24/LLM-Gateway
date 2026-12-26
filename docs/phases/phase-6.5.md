# Phase 6.5 · Distributed traffic controls

## Try it

1. Sign in as an owner or admin and open **API keys → Traffic limits**. Select the workspace, active application or a key. Limits start unset to preserve existing deployments.
2. Set application requests per minute to 2 and concurrency to 1. Save. In the playground select mock/echo and submit three short requests within 30 seconds. The third should return 429. The next credit is available 30 seconds after the first admission.
3. Clear both fields and save to remove the application limits. Workspace and key restrictions still apply.

The management API uses GET and PUT at `/manage/traffic/{level}/{target}` with a console session and X-Workspace-ID. Levels are workspace, application and key. Use the corresponding public ID. PUT replaces all three fields. An empty object clears that level. This example permits an initial burst of 60 calls, refills one request credit per second, and limits simultaneous calls to four.

```json
{"rpm": 60, "tpm": 120000, "concurrency": 4}
```

## What counts

- Every relevant scope must admit the call. A higher key limit cannot override a lower workspace limit. Key generations share their original traffic policy, bucket and concurrency slots. Temporary playground and evaluation keys still consume workspace and application capacity.
- Request and token buckets each hold one minute of credits and refill continuously using Redis server time. Requests spend one RPM credit per logical admission. Every additional retry or fallback is checked for token capacity. Conservative reservations are retained on provider failure.
- TPM measures reserved units. With max_tokens, each message costs its UTF-8 byte length plus eight, plus the output cap and any structured output schema bytes. A four-byte prompt with an eight-token cap reserves 20 units. Without a cap the first reservation uses the largest eligible model context. Set a cap in the playground or SDK to avoid an unexpectedly large reservation. Actual provider billing may differ.
- The concurrency lease spans retries and is released on completion or cancellation. After worker loss it expires in 360 seconds, longer than the maximum 300-second request deadline. Existing calls are not cancelled by a policy edit.
- A Lua script checks all levels before debiting. PostgreSQL first reserves the lifetime quota in a savepoint and rolls it back on Redis denial. The database connection is released before inference. PostgreSQL and Redis have no shared commit protocol. A crash or ambiguous timeout can conservatively consume traffic credits until refill. These controls do not enforce spending budgets.

## Operations

Back up PostgreSQL and apply migration 0015_traffic before running the API. Downgrade refuses to discard configured rules. Compose uses Redis 7 on its internal network with append-only persistence, a dedicated volume and no published Redis port. Use a dedicated, protected single Redis instance shared by all workers. For an external deployment supply REDIS_URL through your secrets manager and use authenticated TLS. Cluster sharding is unsupported. Avoid eviction or flushing the data because lost counters can reset available capacity.

PostgreSQL stores the limits. Redis receives opaque scope IDs, random lease IDs, timestamps and numeric values. It receives no prompts, completions or bearer secrets. Configured policies fail closed if the Redis client is absent or unreachable. Unrestricted calls do not require Redis. Readiness checks Redis when a URL is set.

| Inference status | Meaning |
| --- | --- |
| 429 request_rate_limited | Wait for request credits to refill |
| 429 token_rate_limited | Wait for refill or lower the requested output cap |
| 429 concurrency_limited | Wait for another request to finish |
| 503 traffic_unavailable | Check Redis availability and policy configuration |
| 429 key_quota_exhausted | Lifetime allowance exhausted, waiting will not refill it |

Run pytest with TEST_DATABASE_URL and TEST_REDIS_URL set to isolated test services. The traffic suites cover cross-client bursts, partial debit prevention, refill, outage handling, tenant isolation, quota rollback, rotation, concurrency, retries and evaluation dispatch. No hosted credentials are needed.
