# Phase 6.2 · Workspaces and access

## Try it with two accounts

1. Complete [account enrollment](phase-6.1.md) separately for each person. A team code grants membership only.
2. Open Workspaces, create a workspace and choose a template. Select the teammate's email and role. Deliver the displayed code privately. The gateway stores a digest and sends no email.
3. In another browser profile, sign in with the invited email and paste the code into Workspaces. Codes expire after 24 hours, can be cancelled and work once.
4. Switch workspaces in the console. The selection belongs to the session. Tabs sharing a cookie share the selection. Refresh a stale tab before retrying. Send X-Workspace-ID on management calls to reject a stale selection. Older clients omitting it use the active session workspace.

## Access

| Role | Access |
| --- | --- |
| Viewer | Application list and limited summaries without key details or request history |
| Developer | Also manages applications and keys, inspects requests and runs evaluations |
| Admin | Also manages devices, evaluation baselines and lower-role members |
| Owner | Also appoints and manages admins |

The owner stays fixed. Ownership transfer and workspace deletion are outside this release. Reducing access or removing a member revokes their workspace-issued keys, devices, unused pairing codes and invitations. Review historical keys and devices manually if their issuer was unknown before migration.

## Defaults and limits

Template version 1 seeds editable application settings in the console. Personal and Research share manual defaults. Development enables automatic routing. Production selects the production environment. Privacy enforces local-only routing and prohibits cross-provider fallback on the server. New spaces start with mock/echo.

Set MAX_OWNED_WORKSPACES and MAX_WORKSPACE_APPS to positive integers in Compose to limit creation. Unset values leave creation uncapped. Creation serializes on the account or workspace row so concurrent requests cannot both claim the last slot. Limits do not remove existing resources or enable billing.

## PostgreSQL operations

Back up the database before running the Compose migration. Revision 0012_workspaces requires a migration principal that can create and grant roles and manage the tables. It creates a non-login gateway_console_<database OID> role. After restoring into another database, provision the matching role, grants and policy bindings for its OID before serving traffic.

The console verifies active membership before setting the database role and workspace for the current transaction. PostgreSQL row policies isolate scoped console queries even when pooled connections are reused. Identity and team administration, gateway dispatch and maintenance retain privileged paths with separate application checks. This is not a database-wide sandbox for privileged code.

Run pytest tests/test_workspaces.py tests/test_tenant_audit.py against a disposable migrated database. These tests exercise pooled connection reuse, tenant boundaries, concurrent creation and access changes including outstanding pairing codes.
