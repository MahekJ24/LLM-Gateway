# Chat completions · Phase 1

POST /v1/chat/completions requires one Authorization header using Bearer and a gateway key. /openapi.json and /contract/openapi.json describe the same running API. /docs offers interactive requests. OpenAI Chat Completions compatibility is limited to the documented fields.

Select an authorized alias or provider/model. Include at least one nonempty text message with system, user or assistant role. Gemini requires leading system instructions. Optional fields include temperature from 0 to 2, positive max_tokens and stream=false. The routing object can narrow privacy_policy and allowed_providers. Explicit null restrictions, duplicate JSON keys, unknown fields and streaming fail validation. The auto selector is reserved for Phase 2. Task and fallback hints do not trigger a model change.

## Structured outputs

Supply this response_format object for strict output validation.

```json
{"type":"json_schema","json_schema":{"name":"classification","strict":true,"schema":{"type":"object","properties":{"category":{"type":"string","enum":["billing","support"]}},"required":["category"],"additionalProperties":false}}}
```

The schema supports a flat closed object, all fields required, scalar types and string enums. No remote references or nested schemas. A mismatch produces 502 output_schema_mismatch. The deterministic mock echoes the last message for text and generates schema-shaped values for structured requests. It does not evaluate meaning.

## Responses

Successful replies contain choices, actual qualified model, nullable usage, and gateway metadata with provider, latency_ms and request_id. X-Request-ID matches the metadata or error ID. Missing token counts remain null.

Errors use error.type, code, message, request_id, retryable. Expect 400 for malformed or unsupported input, 401 for invalid keys, 403 for denied selection, 429 for upstream throttling, 502 for protocol failures, 503 for unavailable dependencies and 504 for deadlines. On 500 accounting_unconfirmed the provider may already have charged. Disable client automatic retries and inspect request history before resubmitting.
