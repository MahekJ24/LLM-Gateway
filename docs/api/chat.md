# Chat contract · proposal for review

POST /v1/chat/completions with a gateway bearer key. Target non-streaming text and JSON in an OpenAI-compatible subset. No compatibility claims until tested.

| Field | Proposed interpretation |
| --- | --- |
| model | Registered alias or reserved auto selector |
| messages | Nonempty ordered role and text pairs |
| response_format.type | text or json_object. Validate JSON before reporting success |
| stream | Omitted or false |
| routing | Optional gateway extension carrying task, privacy policy, allowed providers and allow_fallback |

Reject unsupported fields explicitly. A named model requires both application permission and explicit request opt-in for fallback. For auto, inherit authorized application defaults. Restrictions only narrow eligibility.

Success should include id, object, created, actual model, choices and usage. Map input/output counts to prompt_tokens and completion_tokens. Keep request ID, selected provider and latency_ms in a gateway extension. Missing usage stays unknown.

Proposed errors include error.type, code, message, request_id and retryable. Use 400 for unsupported input, 401 for invalid gateway credentials, 403 for prohibited selection, 503 for exhausted eligible providers and 504 for an expired deadline. Distinguish no_permitted_fallback from temporary provider unavailability. Never echo raw provider errors.

Review before finalizing OpenAPI: reserve auto, agree on JSON object versus schema enforcement, and choose how clients receive unknown token counts.
