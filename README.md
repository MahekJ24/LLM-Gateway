# LLM Gateway

A self-hosted gateway for applications that use local and hosted language models. The goal is to route requests under explicit privacy rules, recover from provider failures and compare model quality before shipping changes.

**Status · Phase 0 planning.** This branch contains design documents only. There is no runnable service yet.

Start with the [roadmap](docs/ROADMAP.md) or [Phase 0 plan](docs/phases/phase-0.md). The [master specification](docs/MASTER_SPEC.md) defines acceptance criteria.

## Example scenario

An application handling private documents permits only same-host inference. If its local model fails, the gateway must report why no permitted fallback exists. A healthy hosted model remains ineligible. The test must verify both the error and the absence of outbound hosted calls.

## Design review

- [Chat API proposal](docs/api/chat.md)
- [Architecture and trust boundaries](docs/architecture/overview.md)
- [Database decision awaiting review](docs/adr/0001-persistence.md)
- [Engineering topics](docs/LEARNING.md) · [Change history](CHANGELOG.md) · [Contributor context](AI_CONTEXT.md)
