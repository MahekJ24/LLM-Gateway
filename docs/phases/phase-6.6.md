# Phase 6.6 · Monthly provider budgets

## Set a budget

Open **API keys → Provider budgets** as a workspace owner or admin. Choose a workspace, application or gateway key. Rotated keys share the original key's policy and balance. Each applicable limit must admit the attempt, including playground and evaluation calls under their workspace and application.

| Mode | Console threshold alerts | Block over-limit attempts |
| --- | --- | --- |
| Disabled (initial default) | No | No |
| Soft | Yes | No |
| Hard | No | Yes |
| Hybrid | Yes | Yes |

Alerts appear in the selected budget's summary. Choose any of 50, 80, 90 and 100 percent. Each percentage is recorded once per UTC calendar month when settled spend reaches it. Existing alerts remain visible after changing thresholds. The gateway sends no email or webhook.

Tracking starts when each policy is enabled. Enabling a policy does not backfill past spend. Disabling it stops new holds at that level. Existing holds can still settle. Editing or re-enabling the policy preserves the month's spending. Balances are attributed to the UTC month of admission, even when reconciliation happens later.

Only workspace-owned Gemini requests participate. Mock responses, device capacity, local Ollama and workspace creation limits remain separate. Standalone CLI applications without a workspace have no budget hierarchy.

## Walkthrough

A workspace has $10.00 left. At the configured rates, the first request reserves $7.00. A concurrent request requiring $5.00 is denied under hard or hybrid enforcement. If the first call settles at $4.00, the workspace now has $6.00 available. If it times out, the full $7.00 stays reserved until reviewed. Every retry or fallback to a billable model needs its own reservation.

Use the operator CLI price command to register rates for a permitted model. Rates are USD per million input and output tokens. Verify the current provider rates before entering them. Set max_tokens on the request or enter Maximum output tokens in the playground. Hard and hybrid enforcement reject missing rates or an absent output cap.

Reservation estimates use UTF-8 input bytes, message overhead, any response schema and the requested output cap. Settlement uses provider-reported counts, including reported Gemini reasoning tokens, and the version of pricing selected for that attempt. All ledger amounts are decimal USD with 12 fractional digits. These controls bound admitted estimates. Tokenizer differences, additional provider fees or stale pricing can cause invoice totals to differ. Actual reported costs are recorded even if higher than the reservation.

## Management API

Use a management bearer session and X-Workspace-ID. GET or PUT /manage/budgets/{level}/{target} with workspace, application or key as the level and its public ID as the target. PUT replaces the policy. Send USD amounts as decimal strings.

```json
{"mode":"hybrid","limit_usd":"25.00","thresholds":[50,80,90,100]}
```

The response includes spent_usd, reserved_usd, unknown (unbounded or unpriced open holds), alerts and pending. Pending shows the oldest 50 reviewable charges across all months. Use period and request ID to identify the original attempt. Amounts in the header cover the current month only. Budget denials return 429 with budget_exceeded, budget_unpriced or budget_unbounded. Waiting briefly will not fix these conditions.

## Review uncertain attempts

Missing usage or uncertain provider failures retain the hold. A worker interruption leaves a hold reviewable after six minutes. Compare the provider billing record with the request, attempt and model before settling. In the console enter the verified USD charge and confirm, or POST /manage/budgets/reconcile/{reservation_id} with an actual_usd string. Enter zero only for verified non-billable attempts. A second settlement returns 409. The ledger stores the reviewing account, timestamp and amount. Reconciliation changes the ledger without fabricating provider usage in request reports.

## Operations and tests

Back up PostgreSQL and migrate to 0016_budgets. Separate ledger tables survive request-history cleanup. Downgrade refuses to discard budget data. Use a database role with the migration privileges described in the workspace guide.

The gateway locks applicable policies in scope order and stages all holds and lifetime quota changes in a savepoint. A budget denial rolls these back before Redis admission. Redis denial rolls them back as well. A Redis debit cannot be atomically undone after an ambiguous PostgreSQL commit. No database connection is held during model inference. Settlement locks the reservation, applies its charge to each balance once and finalizes attempt accounting in the same transaction.

Run pytest tests/test_budgets.py tests/test_budget_audit.py against a disposable migrated database. Tests simulate provider calls and cover six-way contention, quota rollback, price changes, retries, fallback, rotation, tenant isolation, duplicate settlement, crash recovery and reconciliation.
