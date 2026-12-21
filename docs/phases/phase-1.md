# Phase 1 · Core gateway

Base the branch on the reviewed Phase 0 checkout fix. Keep main unchanged for the owner.

1. Independent auditor runs failing migration, registry, CLI, HTTP and provider tests first. Preserve previous health checks and replace the obsolete chat 404 expectation.
2. Add a reversible empty-install migration for configuration, applications, hashed keys and operational history. Provision through a local CLI.
3. Implement mock, loopback Ollama and hosted Gemini behind one async interface. Check per-key models, application policy, request restrictions and output capabilities before dispatch.
4. Commit pending metadata before inference, release the pool slot and validate output before durable finalization. Return sanitized traceable errors. No auto routing or retries of inference in this phase.
5. Audit integration, privacy, revocation, rollback, Compose and CI. Verify live providers separately when available. Never claim a simulated test as live evidence.

Risks include external credentials, stale policy, ambiguous accounting commits and provider data leakage. Record mitigations in ADR 0003. Keep UI work for Phase 6.
