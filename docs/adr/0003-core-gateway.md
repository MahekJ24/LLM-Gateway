# ADR 0003 · Manual dispatch

Phase 1 uses a shared asynchronous adapter interface with HTTPX, the existing test transport. Fixed Gemini and loopback Ollama origins prevent client destination overrides. Disable environment proxies and redirects. Only permit local weights on an operator-controlled loopback Ollama instance. A loopback address cannot attest what a downstream process does. Run a trusted server with cloud inference disabled. Reject cloud-tagged models. Never grant a hosted capability by default.

Generate 256 random bits per application key and reveal the bearer secret once. Store SHA-256 digests for indexed lookup of high-entropy keys. Human-chosen passwords are unsupported. Local operators administer the registry via CLI. Intersect the key's grants, provider and model switches, application provider set and request restrictions. Reject duplicate JSON keys and null restrictions. Do not persist unrecognized model names or message bodies.

The service commits the routing decision before dispatch. A blocked route has no attempt. One admitted attempt has a 90 second upper bound. Validate structured answers locally. Retry an ambiguous final accounting transaction once using idempotent assignments. Never replay the provider call. Operators can reconcile stale pending rows after ten minutes without guessing usage. This leaves substantial margin over request deadlines. Limit reconciliation to 500 requests per transaction.

A conservative UTF-8 byte estimate plus message overhead and completion reservation provides a local preflight check. Tokenization is provider-specific and the provider can still reject an input. Unsupported options and schema types fail explicitly. No adaptive selection, fallback or inference retries in Phase 1.
