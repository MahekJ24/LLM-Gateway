# Phase 6.4 · Application keys

## Issue a key

Sign in as a workspace developer, admin or owner. Choose an application, open API keys and select New API key. Choose scopes and models, then optionally set a local expiry and lifetime request count. Copy the secret once into your application's secret manager. The console subsequently shows only a prefix and metadata. Send the secret as a bearer token to the gateway.

| Scope | Access |
| --- | --- |
| inference | POST /v1/chat/completions using the selected models within current policy |
| usage | GET /v1/usage and /v1/usage/daily for the entire application |
| requests | GET /v1/requests for the entire application |

New console keys default to inference only. Report access includes other models and keys in the application. Only grant report scopes to trusted readers. Application keys cannot administer the console or start evaluations.

## Management API

Use a management session and X-Workspace-ID. POST to /manage/apps/{aid}/keys with a body like this.

```json
{
  "name": "Django staging",
  "scopes": ["inference"],
  "models": ["mock/echo"],
  "expires_at": "2030-01-01T00:00:00Z",
  "max_requests": 1000
}
```

Supply a future timestamp with a timezone or omit it for no expiry. Omitting models snapshots current application models. New assignments never expand this snapshot. Removing a model blocks it even for an existing key, including automatic routing and fallback. Restoring a previously selected model can make it available again.

## Rotate and revoke

POST /manage/apps/{aid}/keys/{kid}/rotate with `{"overlap_seconds":3600}`. Choose 0 for immediate retirement or up to 86400 seconds for a staged rollout. Rotation returns a new secret once, preserves the original expiry and limits the old key to the shorter of the grace period and its remaining life. Each generation can be rotated once. Update clients and verify the replacement's last use. DELETE /manage/apps/{aid}/keys/{kid} revokes that individual key. Revoke all exposed generations if several secrets leaked.

An application with 2 requests remaining before rotation still has 2 across both keys. PostgreSQL atomically increments one shared counter per admitted inference request before provider dispatch. A later provider failure still counts. Retries and fallback attempts do not consume another unit. Scope or model denials and report reads consume none. This lifetime cap does not refill. Separate keys issued independently have separate allowances. Rate controls are planned in Phase 6.5.

Invalid, expired or revoked keys return 401. Missing scopes return 403. An exhausted cap returns 429 with key_quota_exhausted. Last use is recorded on admission or authorized report access.

## Migration

Back up PostgreSQL and apply 0014_keys before starting the new API. Existing keys retain their report access and legacy model behavior. Their historical counters and last-use data cannot be reconstructed. Issue new restricted keys and revoke old ones to narrow access. Rotation preserves existing scopes. Downgrade refuses to discard active key policy data.

Run pytest tests/test_key_lifecycle.py tests/test_key_audit.py on an isolated migrated database to check concurrent admission, rotation, scope separation and workspace isolation.
