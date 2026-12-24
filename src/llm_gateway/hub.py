"""One event loop owns each live socket and its bounded set of pending jobs."""

import asyncio
from collections.abc import Awaitable, Callable
from typing import Literal
from uuid import uuid4

from fastapi import WebSocket, WebSocketDisconnect
from pydantic import BaseModel, ConfigDict, Field, field_validator

from .contracts import ChatRequest
from .providers import Completion, ProviderFailure
from .reliability import Circuit


class Frame(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", hide_input_in_errors=True)


class Hello(Frame):
    models: list[str] = Field(min_length=1, max_length=32)
    capacity: int = Field(default=1, ge=1, le=4)

    @field_validator("models")
    @classmethod
    def local(cls, values: list[str]) -> list[str]:
        import re

        if len(set(values)) != len(values) or any(
            "cloud" in v.lower()
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,89}", v)
            for v in values
        ):
            raise ValueError("Invalid local model")
        return values


class Reply(Frame):
    id: str = Field(pattern="^[a-f0-9]{32}$")
    content: str | None = Field(default=None, max_length=262144, repr=False)
    finish: Literal["stop", "length"] = "stop"
    input_tokens: int | None = Field(default=None, ge=0, le=10000000)
    output_tokens: int | None = Field(default=None, ge=0, le=10000000)


class Link:
    def __init__(self, ws: WebSocket, hello: Hello):
        self.ws = ws
        self.hello = hello
        self.jobs: dict[str, asyncio.Future[Reply | None]] = {}
        self.slots = asyncio.Semaphore(hello.capacity)
        self.circuit = Circuit(provider="ollama")
        self.closed = False
        self.waiting = 0

    def stop(self) -> None:
        self.closed = True
        for future in self.jobs.values():
            if not future.done():
                future.set_result(None)

    async def run(
        self, name: str, req: ChatRequest, recheck: Callable[[], Awaitable[None]]
    ) -> Completion:
        if self.waiting >= self.hello.capacity + 5 or name not in self.hello.models:
            raise ProviderFailure("device_unavailable", 503)
        self.waiting += 1
        try:
            async with self.slots:
                await recheck()
                if self.closed:
                    raise ProviderFailure("device_unavailable", 503)
                job = uuid4().hex
                future = self.jobs[job] = asyncio.get_running_loop().create_future()
                try:
                    await self.ws.send_json(
                        {
                            "id": job,
                            "model": name,
                            "messages": [m.model_dump() for m in req.messages],
                            "temperature": req.temperature,
                            "max_tokens": req.max_tokens,
                        }
                    )
                    reply = await future
                except (RuntimeError, OSError, WebSocketDisconnect):
                    raise ProviderFailure("device_interrupted", 503) from None
                finally:
                    del self.jobs[job]
                if reply is None:
                    raise ProviderFailure("device_interrupted", 503)
                if not reply.content:
                    raise ProviderFailure("device_failed", 502)
                return Completion(
                    reply.content, reply.input_tokens, reply.output_tokens, reply.finish
                )
        finally:
            self.waiting -= 1
