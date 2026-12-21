# Chat contract · Phase 0

POST /v1/chat/completions with a gateway bearer key. Target non-streaming text and JSON in an OpenAI-compatible subset. No compatibility claims until tested.

| Field | Proposed interpretation |
| --- | --- |
| model | Registered alias, provider/model ID or reserved auto selector |
| messages | Nonempty ordered role and text pairs |
| response_format.type | text or json_schema. Validate structured output against the supplied schema before reporting success |
| stream | Omitted or false |
| routing | Optional gateway extension carrying task, privacy policy, allowed providers and allow_fallback |

Reject unsupported fields explicitly. A named model requires both application permission and explicit request opt-in for fallback. For auto, inherit authorized application defaults. Restrictions only narrow eligibility.

Success should include id, object, created, actual model, choices and usage. Map input/output counts to prompt_tokens and completion_tokens. Keep request ID, selected provider and latency_ms in a gateway extension. Missing usage stays unknown.

Proposed errors include error.type, code, message, request_id and retryable. Use 400 for unsupported input, 401 for invalid gateway credentials, 403 for prohibited selection, 503 for exhausted eligible providers and 504 for an expired deadline. Distinguish no_permitted_fallback from temporary provider unavailability. Never echo raw provider errors.

## Approved direction

Accept aliases and provider-qualified IDs for manual selection and reserve `auto` for rule-based routing. Define JSON Schema mode in Phase 0 and enforce it from Phase 1. Return null for unavailable token counts and add explicitly labelled estimates where feasible in Phase 3. Use FastAPI with /docs, /redoc, /openapi.json, /health/live, /health/ready and /metrics. Restrict operational access appropriately.

## Initial schema subset

Example response_format field value

```json
{"type":"json_schema","json_schema":{"name":"classification","strict":true,"schema":{"type":"object","properties":{"category":{"type":"string","enum":["billing","support"]}},"required":["category"],"additionalProperties":false}}}
```

Start with closed objects, required fields, strings, numbers, integers, booleans and string enums. Document extensions as support grows. Reject malformed schemas, unsupported keywords and external references before dispatch. Never fetch remote schemas. Check model support on every selection and fallback. Never silently downgrade to plain JSON.

Parse the assistant content and validate locally before returning success. For this example, accept {"category":"support"} and reject missing fields, extra fields and unknown categories. Test invalid JSON separately. On upstream mismatch propose 502 output_schema_mismatch with a request ID and no raw content. Preserve usage for failed attempts. Phase 4 evaluates datasets separately.

## Checking compatibility

The running service exposes the generated draft at /contract/openapi.json. The request schema accepts a flat closed object with required scalar fields. Nested objects, arrays, external references and streaming are unsupported. The example above is valid. Replacing the category definition with an external reference or omitting category from required must fail validation. Model output enforcement and OpenAI client interoperability testing begin in Phase 1.
