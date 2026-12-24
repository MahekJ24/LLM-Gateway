# 0004 · Workspace ownership and outbound devices

Accepted for Phases 3.5 and 3.6. This record extends [persistence](0001-persistence.md), [foundation](0002-foundation.md) and [gateway](0003-core-gateway.md). The aim is a usable self-hosted portfolio service with a path to managed deployment.

## Decisions carried forward

- FastAPI serves a versioned HTTP chat interface with manual or ordered automatic selection and a constrained JSON Schema mode. Stabilize non-streaming requests before streaming or a dedicated SDK. Use deterministic mock providers in CI and explicitly enabled live tests separately.
- Keep one PostgreSQL database with config, operational and analytics concerns separated. Keep requests separate from attempts. Use short pooled transactions around inference, composite indexes and cursor pagination. Price estimates retain the historical rate version. Revisit automated pricing and extra indexes with production evidence.
- Application policy bounds request policy. Flexible, provider_restricted and local_only always respect allowlists, model capabilities and explicit cross-provider consent. Fail closed. Preserve decisions, blocked transitions and attempt outcomes without exporting prompts, responses or credentials to logs, monitoring or evaluation.
- Bring ownership forward before further routing work. Provision owners by CLI, one active owner workspace per login, independent revocable gateway keys per application. Preserve unassigned legacy CLI apps. The operator controls provider secrets. Defer self-service signup, team roles, OAuth and managed or hybrid credential storage. Keep sample views distinct from authenticated metrics and retain all three themes.
- Use test-first changes and independent cross-module audits on phase branches. Target moderate traffic, a small M1 laptop and later VM deployment. Cloud infrastructure planning follows the MVP.

## Connector choices

Use an outbound Python CLI with secure WebSockets over TLS. This avoids inbound ports and polling and allows future streaming. Keep Ollama on loopback. Pair once within five minutes, store independent credentials in the OS keyring and allow immediate revocation. Consider mutual TLS and a background service later.

Support multiple devices per workspace. Discover installed models locally, require local approval before advertisement and explicit cloud-transit approval before listing a model for assignment. Application model grants bind a specific device. Never pull models or accept commands, paths or destinations from the gateway.

Local-only limits inference providers. The cloud gateway sees plaintext in memory. Keep device-only residency unavailable until a local endpoint can enforce synchronized policies without transmitting content. Never silently downgrade residency. TLS alone cannot hide plaintext from the gateway operator.

Start with one concurrent job per device, bounded waiting, 15-second heartbeats, 45-second expiry and randomized reconnect delays up to 60 seconds. Keep connections in one process. Coordinate dispatch and revocation across workers before horizontal scaling. PostgreSQL stores registration, authorization and history. Reuse attempt accounting for device usage. No durable prompt queue.
