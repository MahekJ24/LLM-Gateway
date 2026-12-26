from . import registry
from .contracts import ChatRequest, JsonOutput


class Rejected(Exception):
    def __init__(self, status: int, code: str):
        self.status = status
        self.code = code
        super().__init__(code)


def effective_policy(req: ChatRequest, app: registry.Grant) -> str:
    hints = req.routing
    policies = (app.policy, hints.privacy_policy if hints else None)
    if "local_only" in policies:
        return "local_only"
    if (
        "provider_restricted" in policies
        or app.providers
        or (hints and hints.allowed_providers)
    ):
        return "provider_restricted"
    return "flexible"


def check(
    req: ChatRequest, app: registry.Grant, model: registry.Model | None
) -> Rejected | None:
    if model is None:
        return Rejected(403, "model_not_permitted")
    hints = req.routing
    provider = model.provider
    if app.policy not in {"flexible", "provider_restricted", "local_only"} or (
        app.policy == "provider_restricted" and not app.providers
    ):
        return Rejected(403, "policy_invalid")
    if set(app.providers) - {"mock", "ollama", "gemini"} or provider not in {
        "mock",
        "ollama",
        "gemini",
    }:
        return Rejected(403, "policy_invalid")
    if app.providers and provider not in app.providers:
        return Rejected(403, "provider_restricted")
    if (
        hints
        and hints.allowed_providers
        and set(hints.allowed_providers) - {"mock", "ollama", "gemini"}
    ):
        return Rejected(403, "policy_invalid")
    if hints and hints.allowed_providers and provider not in hints.allowed_providers:
        return Rejected(403, "provider_restricted")
    if effective_policy(req, app) == "local_only" and provider not in {
        "mock",
        "ollama",
    }:
        return Rejected(403, "local_only")
    if model.tasks and (not hints or hints.task not in model.tasks):
        return Rejected(403, "task_mismatch")
    if app.max_cost_micros is not None and (
        model.cost_micros is None or not 0 <= model.cost_micros <= app.max_cost_micros
    ):
        return Rejected(403, "cost_limit")
    if isinstance(req.response_format, JsonOutput) and not model.structured:
        return Rejected(400, "unsupported_output")
    budget = token_budget(req, 1)
    if budget > model.context_limit:
        return Rejected(400, "context_limit")
    return None


def fallback_enabled(req: ChatRequest) -> bool:
    flag = req.routing.allow_fallback if req.routing else None
    return req.model == "auto" if flag is None else flag


def plan(
    req: ChatRequest,
    app: registry.Grant,
    models: list[registry.Model],
    *,
    cross_provider: bool = False,
) -> list[registry.Model]:
    eligible: list[registry.Model] = []
    for index, model in enumerate(models):
        if check(req, app, model):
            if index == 0 and req.model != "auto":
                return []
            continue
        if (
            eligible
            and model.provider != eligible[0].provider
            and cross_provider is not True
        ):
            continue
        if model not in eligible:
            eligible.append(model)
        if not fallback_enabled(req):
            break
    return eligible


def token_budget(req: ChatRequest, default_output: int) -> int:
    # Conservative byte budget until provider tokenization is available.
    budget = sum(len(m.content.encode()) + 8 for m in req.messages) + (
        req.max_tokens or default_output
    )
    if isinstance(req.response_format, JsonOutput):
        budget += len(req.response_format.model_dump_json(by_alias=True).encode())
    return budget
