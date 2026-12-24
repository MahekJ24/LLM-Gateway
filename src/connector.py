# /// script
# requires-python = ">=3.11"
# dependencies = ["httpx>=0.28,<1","websockets>=15,<17","typer>=0.16,<1","keyring>=25,<27","pydantic>=2.11,<3"]
# ///
"""Standalone outbound Ollama connector. Run with uv run src/connector.py."""

import asyncio
import getpass
import json
import random
import re
import sys
from typing import Any, Literal
from urllib.parse import urlsplit

import httpx
import keyring
import typer
from pydantic import BaseModel, ConfigDict, Field
from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import InvalidStatus, WebSocketException

cli = typer.Typer(pretty_exceptions_enable=False)
LOCAL = "http://127.0.0.1:11434"


class Direct(connect):
    def process_redirect(self, exc: Exception) -> Exception:
        return exc


def origin(url: str) -> str:
    parsed = urlsplit(url)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username is not None
        or parsed.path not in ("", "/")
        or parsed.query
        or parsed.fragment
        or not re.fullmatch(r"[a-zA-Z0-9.-]+(:[0-9]+)?", parsed.netloc)
    ):
        raise typer.BadParameter("Supply the HTTPS gateway origin only")
    return "https://" + parsed.netloc.lower()


def local_names(rows: list[dict[str, Any]]) -> list[str]:
    return sorted(
        {
            r["name"]
            for r in rows
            if isinstance(r.get("name"), str)
            and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,89}", r["name"])
            and "cloud" not in r["name"].lower()
            and not r.get("remote_host")
            and not r.get("remote_model")
        }
    )


class Wire(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)


class Message(Wire):
    role: Literal["system", "user", "assistant"]
    content: str = Field(min_length=1, max_length=2048)


class Job(Wire):
    id: str = Field(pattern="^[a-f0-9]{32}$")
    model: str
    messages: list[Message] = Field(min_length=1, max_length=256)
    temperature: float | None = Field(ge=0, le=2)
    max_tokens: int | None = Field(ge=1, le=2048)


async def infer(
    client: httpx.AsyncClient, job: Job, allowed: list[str]
) -> dict[str, Any]:
    if (
        job.model not in allowed
        or sum(len(m.content.encode()) + 8 for m in job.messages)
        + (job.max_tokens or 1)
        > 2048
    ):
        raise ValueError
    info = (
        (await client.post("/api/show", json={"model": job.model}))
        .raise_for_status()
        .json()
    )
    if (
        info.get("remote_model")
        or info.get("remote_host")
        or "completion" not in info.get("capabilities", [])
    ):
        raise ValueError
    options: dict[str, Any] = {"num_predict": job.max_tokens or 512, "num_ctx": 2048}
    if job.temperature is not None:
        options["temperature"] = job.temperature
    data = (
        (
            await client.post(
                "/api/chat",
                json={
                    "model": job.model,
                    "messages": [m.model_dump() for m in job.messages],
                    "stream": False,
                    "options": options,
                },
            )
        )
        .raise_for_status()
        .json()
    )
    if data.get("done") is not True or data["message"]["role"] != "assistant":
        raise ValueError
    return {
        "id": job.id,
        "content": data["message"]["content"],
        "input_tokens": data.get("prompt_eval_count"),
        "output_tokens": data.get("eval_count"),
        "finish": "length" if data.get("done_reason") == "length" else "stop",
    }


async def heartbeat(ws: ClientConnection) -> None:
    while True:
        await asyncio.sleep(15)
        await ws.send('{"heartbeat":true}')


async def execute(
    ws: ClientConnection, client: httpx.AsyncClient, job: Job, allowed: list[str]
) -> None:
    try:
        async with asyncio.timeout(85):
            result = await infer(client, job, allowed)
    except (
        TimeoutError,
        httpx.HTTPError,
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
    ):
        result = {"id": job.id}
    await ws.send(json.dumps(result))


async def serve(
    ws: ClientConnection, client: httpx.AsyncClient, allowed: list[str], capacity: int
) -> None:
    await ws.send(json.dumps({"models": allowed, "capacity": capacity}))
    if json.loads(await asyncio.wait_for(ws.recv(), 10)) != {"ready": True}:
        raise ValueError
    typer.echo("Connected. Press Ctrl-C to stop.")
    pulse = asyncio.create_task(heartbeat(ws))
    active: set[asyncio.Task[None]] = set()
    try:
        async for raw in ws:
            job = Job.model_validate_json(raw)
            if len(active) >= capacity:
                await ws.send(json.dumps({"id": job.id}))
                continue
            task = asyncio.create_task(execute(ws, client, job, allowed))
            active.add(task)
            task.add_done_callback(active.discard)
    finally:
        tasks = [pulse, *active]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def run(url: str, token: str, allowed: list[str], capacity: int) -> None:
    delay = 1
    async with httpx.AsyncClient(base_url=LOCAL, trust_env=False, timeout=85) as client:
        while True:
            try:
                async with Direct(
                    "wss" + url[5:] + "/manage/connect",
                    additional_headers={"Authorization": "Bearer " + token},
                    proxy=None,
                    compression=None,
                    ping_interval=15,
                    ping_timeout=30,
                ) as ws:
                    delay = 1
                    await serve(ws, client, allowed, capacity)
                    if ws.close_code == 1008:
                        raise typer.Exit(1)
            except InvalidStatus as exc:
                if exc.response.status_code < 500:
                    typer.echo("Device authentication rejected. Check registration.")
                    raise typer.Exit(1) from None
            except (OSError, WebSocketException, TimeoutError, ValueError):
                pass
            typer.echo("Disconnected. Retrying…")
            await asyncio.sleep(random.uniform(1, delay))
            delay = min(60, delay * 2)


@cli.command()
def login(gateway: str) -> None:
    url = origin(gateway)
    if not sys.stdin.isatty():
        raise typer.Exit(1)
    code = getpass.getpass("Single-use pairing code: ")
    with httpx.Client(trust_env=False) as client:
        res = client.post(url + "/manage/pair", json={"code": code})
        if res.status_code != 200:
            typer.echo("Pairing failed. Check the code and expiry.")
            raise typer.Exit(1)
        keyring.set_password("llm-gateway", url, res.json()["token"])
    typer.echo("Paired. Start the connector to approve local models.")


@cli.command()
def start(gateway: str, capacity: int = typer.Option(1, min=1, max=4)) -> None:
    url = origin(gateway)
    token = keyring.get_password("llm-gateway", url)
    if not token:
        typer.echo("Pair this device first.")
        raise typer.Exit(1)
    with httpx.Client(base_url=LOCAL, trust_env=False) as client:
        names = local_names(client.get("/api/tags").raise_for_status().json()["models"])
    typer.echo(
        "Gateway can read prompts and responses. Approve installed local models only."
    )
    allowed = [
        name
        for name in names
        if typer.confirm("Share " + name + " with " + url + "?", default=False)
    ]
    if not 1 <= len(allowed) <= 32:
        typer.echo("Choose between 1 and 32 models.")
        raise typer.Exit(1)
    asyncio.run(run(url, token, allowed, capacity))


if __name__ == "__main__":
    cli()
