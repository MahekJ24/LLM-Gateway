"""Per-worker provider health. All state changes run synchronously on the event loop."""

import logging
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from functools import lru_cache

log = logging.getLogger(__name__)


def retry_after(value: str | None, now: float) -> float:
    if not value:
        return 0
    value = value.strip()
    if value.isascii() and value.isdecimal():
        return float(value)
    try:
        stamp = parsedate_to_datetime(value)
        if stamp.tzinfo is None:
            return 0
        return max(0, stamp.timestamp() - now)
    except (ValueError, TypeError, OverflowError, OSError):
        return 0


def delay(retry: int, guidance: float) -> float:
    return max(0.25 * 2**retry, guidance)


@dataclass
class Circuit:
    threshold: int = 3
    cooldown: float = 30
    provider: str = ""
    failures: int = 0
    until: float = 0
    probing: bool = False
    generation: int = 0

    def acquire(self, now: float) -> bool:
        if self.probing or now < self.until:
            return False
        if self.failures >= self.threshold:
            self.probing = True
            log.info("provider=%s state=half_open", self.provider)
        return True

    def failure(self, now: float, guidance: float = 0) -> None:
        self.probing = False
        self.failures += 1
        if guidance > 0:
            self.until = max(self.until, now + min(guidance, 86400))
            self.generation += 1
        if self.failures >= self.threshold:
            self.until = max(self.until, now + self.cooldown)
            self.generation += 1
            log.warning("provider=%s state=open", self.provider)

    def success(self) -> None:
        if self.failures:
            log.info("provider=%s state=recovered", self.provider)
        self.failures = 0
        self.until = 0
        self.probing = False


@lru_cache(maxsize=2048)
def workspace_circuit(workspace: str, version: int) -> Circuit:
    """Independent, bounded worker-local cooldowns without secret metric labels."""
    return Circuit(provider="gemini")
