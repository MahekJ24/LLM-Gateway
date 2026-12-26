# Phase 6.7 · Workspace activity

Open **Activity** in the selected workspace. Summary counts requests and failures over the last 24 hours. Choose another category to inspect events. Refresh reloads the first page. Load older events uses a cursor. Owners can export the current page as JSON.

| Role | Visible activity |
| --- | --- |
| Owner | All workspace categories and activity exports |
| Admin | Summary, request routing, own security, non-owner operations, administration and budget changes |
| Developer | Summary, request routing, own security and non-owner operations |
| Viewer | Summary and own security |

Security includes successful login and account changes. Workspace switching records the destination. Account enrollment and recovery apply across memberships. Operations include applications, key management, devices and evaluation activity. Administration includes invitations, membership changes, traffic policies and sensitive exports. Budget changes record actions only. Use the Phase 6.6 ledger for financial decisions. Infrastructure logs remain outside this API.

The activity log records successful changes within their database transactions. Failed attempts are not represented as successful changes. It does not backfill earlier actions or record every operator CLI invocation. Request history comes from operational records and follows its own cleanup lifecycle. Its model attempts and blocked transitions are workspace-wide for developer and higher roles.

## Access and privacy

GET /manage/logs accepts category (summary, requests, operations, security, audit or finance), limit (1 to 200, default 50) and before (the previous response's next cursor). Send the session bearer token and X-Workspace-ID. GET /manage/logs/export accepts the same parameters and requires owner access. Downloading a page creates an audit event. Existing dataset export authorization is unchanged. The export event omits dataset contents.

Events use internal IDs, role at the time of the action, category, method and route template. They omit prompt text, answers, credentials, request bodies and emails. Treat exported metadata as sensitive. No inference content capture is enabled. Developer console summaries and evaluation reports hide estimated amounts. Workspace report keys expose financial estimates only when issued by a current owner or admin. Keep these privileged bearer keys private. Standalone operator keys retain their prior behavior.

## Retention and deployment

Back up PostgreSQL and migrate to 0017_logs. The audit table uses workspace row policies and the console role has SELECT and INSERT only. Triggers reject updates, truncation and ordinary deletes. Database superusers can change these protections. This is not externally tamper-proof storage. Downgrade refuses to discard events.

The operator chooses the cleanup schedule. Preview a bounded batch with the following command in the configured API environment.

```sh
python -m llm_gateway.cli prune-audit WORKSPACE_ID --days 90 --limit 500
```

Review the count before adding --apply. The minimum age is 90 days and the maximum batch is 1,000 rows. Repeat until no eligible records remain. Without a scheduled or manual run, events remain stored. The command leaves the financial ledger and request history untouched.

Run pytest tests/test_logs.py tests/test_log_audit.py on a disposable migrated database for retention, mutation protection, cross-tenant access, financial visibility, export and pagination checks.
