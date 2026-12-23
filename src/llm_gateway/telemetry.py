"""Worker-local counters. All labels come from bounded internal classifications."""

from decimal import Decimal

from prometheus_client import CollectorRegistry, Counter, Histogram


class Telemetry:
    def __init__(self, registry: CollectorRegistry):
        buckets = (0.01, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, 60, 90, 180, 300)
        self.chat = Histogram(
            "gateway_chat_seconds",
            "Chat request latency",
            ["status"],
            registry=registry,
            buckets=buckets,
        )
        self.latency = Histogram(
            "gateway_inference_seconds",
            "Provider dispatch latency",
            ["provider"],
            registry=registry,
            buckets=buckets,
        )
        self.attempts = Counter(
            "gateway_attempts",
            "Provider attempts",
            ["provider", "strategy", "outcome"],
            registry=registry,
        )
        self.tokens = Counter(
            "gateway_tokens",
            "Reported tokens",
            ["provider", "direction"],
            registry=registry,
        )
        self.cost = Counter(
            "gateway_estimated_usd",
            "Known USD estimates",
            ["provider"],
            registry=registry,
        )
        self.unknown = Counter(
            "gateway_unknown_costs",
            "Attempts without estimates",
            ["provider"],
            registry=registry,
        )

    def record(
        self,
        provider: str,
        strategy: str,
        outcome: str,
        seconds: float,
        inputs: int | None,
        outputs: int | None,
        cost: Decimal | None,
    ) -> None:
        self.latency.labels(provider).observe(seconds)
        self.attempts.labels(provider, strategy, outcome).inc()
        for direction, count in (("input", inputs), ("output", outputs)):
            if count is not None:
                self.tokens.labels(provider, direction).inc(count)
        if cost is None:
            self.unknown.labels(provider).inc()
        else:
            self.cost.labels(provider).inc(float(cost))
