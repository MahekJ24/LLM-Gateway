# Phase 6.1 · Invite-only identity

Back up PostgreSQL before upgrading. Rebuild and migrate to 0011_identity using the [Compose setup](../../README.md#start-locally). Serve through trusted HTTPS or localhost. No SMTP or OAuth credentials are needed for this release.

## First sign-in

Run the following on the gateway host in a private terminal. Replace the email and workspace name.

```sh
docker compose exec -T api python -m llm_gateway.cli invite you@example.com "Personal"
```

The operator verifies the recipient out of band and privately delivers the code. No email is sent automatically. Never paste codes into chat, URLs or source control. Choose **Sign in → Accept invitation**, enter the invited email, code and a 15–256 character password. Then sign in with the new password. The invitation creates a new owner workspace with mock/echo. Joining an existing team is Phase 6.2.

Codes expire in 24 hours. Issuing another replaces the previous code. Redemption consumes it once in the same transaction as account creation. Codes are stored as hashes. Passwords preserve whitespace and use Argon2id with a random salt, 32 MiB memory, three iterations and parallelism one. Two worker slots per API process bound hashing concurrency. The database connection is released while hashing.

## Existing owners

Choose **Sign in → Set a password with an owner secret**. Enter the original owner secret and new password. Sign in with the displayed account email and new password. Enrollment preserves the account, membership, applications, devices, keys and history. It permanently retires the old owner secret and invalidates every existing browser session. If enrollment fails due to a malformed historical email, contact the operator to review the account. The old secret stays usable after a failed transaction. Legacy sign-in remains available until enrollment.

## Recovery and suspension

Verify identity independently before issuing a recovery code. Anyone holding the code and email could take over the account.

```sh
docker compose exec -T api python -m llm_gateway.cli recover you@example.com
docker compose exec -T api python -m llm_gateway.cli disable-account you@example.com
docker compose exec -T api python -m llm_gateway.cli enable-account you@example.com
```

These are independent commands. Choose **Forgot password?** and use the recovery code within 15 minutes. A new code replaces the previous one. Successful recovery invalidates every session and any remaining legacy secret. Disabling the account clears sessions and outstanding codes. Re-enabling never restores previously revoked sessions. Account suspension affects human access only. Revoke compromised application and device credentials independently.

## Sessions and API

Sessions are opaque bearer tokens valid for one hour. The browser keeps the token in memory. Reloading requires sign-in. In Settings, inspect active sessions, revoke another session, sign out all other sessions or change the password and sign out everywhere. A password change requires the current password. Password checks are limited to five attempts per normalized email per five-minute window, cleared on successful authentication. Protect public-facing origins with additional perimeter throttling.

| Management route | Input |
| --- | --- |
| POST /manage/register or /manage/reset | email, code, password |
| POST /manage/enroll | secret, password |
| POST /manage/login | email and password, or legacy secret |
| POST /manage/password | current, password and a bearer session |
| GET /manage/sessions | bearer session |
| DELETE /manage/sessions/{id} | session public ID or others |
| POST /manage/logout | bearer session |

Database downgrade refuses to discard enrolled password accounts or outstanding codes. Keep backups protected. Public signup, automated mail delivery, delegated roles and federated sign-in are outside this release.
