# Phase 6.3 · Gemini credentials

## Operator setup

Back up PostgreSQL and apply migration 0013_credentials before starting the new API. The same database role requirements as [6.2](phase-6.2.md) apply. Downgrade refuses to discard even disabled policies because that could silently restore a shared billing account.

Existing applications keep using GEMINI_API_KEY until their workspace saves or disables a credential. Leave that variable unset to avoid offering a shared key. CLI applications without workspace ownership use only the environment.

To opt in, generate 32 random bytes once and store the base64 value separately from the database and repository. For example, from a private operator directory outside the checkout, create a new file once with overwrite protection.

```sh
(umask 077 && set -C && openssl rand -base64 32 > gateway-master.key)
export CREDENTIAL_MASTER_KEY="$(cat gateway-master.key)"
```

Supply the same value on every API deployment and replica. Compose passes it to the API environment. Keep a protected backup and restrict access to the container runtime. Missing configuration disables writes and makes saved keys unusable. Malformed configuration prevents startup. Replacing the master key requires re-entering every workspace key during maintenance. Automatic re-encryption and external key custody are future work.

## Workspace workflow

1. Sign in as owner or admin over HTTPS or trusted localhost. Select the workspace and open Providers. Confirm the source and version.
2. Enter a Gemini key and save. Only metadata comes back. Saving does not contact Google, verify the key, grant models or alter routing. Test an approved Gemini model with a non-sensitive prompt before relying on it.
3. Rotate by saving a replacement. New attempts read the new version. Allow in-flight requests to finish and revoke the old key with Google.
4. Disable to remove the stored ciphertext and block the shared key for this workspace. Save another key to resume. Disabling locally does not revoke the upstream key.

GET, PUT and DELETE use /manage/credentials/gemini with the session bearer token. Include X-Workspace-ID to reject stale tabs. PUT accepts a JSON object with a single key field. Source reports configuration, not provider health. Avoid logging request bodies or provider headers in proxies and tracing.

## Trust boundary

PostgreSQL stores a random 12-byte nonce and AES-256-GCM ciphertext with workspace and provider bound as authenticated data. The gateway **can decrypt** keys at runtime. Anyone controlling the API process or both the master key and database may recover them. Database backups can retain older ciphertext. Device-held credentials and external secret managers are deferred.

Each authorized Gemini attempt resolves the workspace from the authenticated application in the pre-dispatch transaction. Decryption failure blocks dispatch. No key is cached across attempts. The per-worker circuit breaker separates workspace versions in a bounded cache. Environment users share a provider circuit. The shared provider metric does not expose individual workspace cooldowns.

Run pytest tests/test_credentials.py tests/test_credential_audit.py on a migrated test database. The tests use synthetic keys and simulated provider HTTP.
