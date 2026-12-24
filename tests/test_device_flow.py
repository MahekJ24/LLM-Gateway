from pathlib import Path

import pytest
from pydantic import ValidationError

from llm_gateway.contracts import ChatRequest
from llm_gateway.hub import Hello


def test_advertisement() -> None:
    for name in ["foo:cloud", "test-cloud", "../foo", "http://foo", "", "a/b"]:
        with pytest.raises(ValidationError):
            Hello(models=[name])
    assert Hello(models=["qwen:1b"]).capacity == 1


def test_device_ui() -> None:
    html = Path("src/llm_gateway/index.html").read_text()
    assert 'href="#devices"' in html and 'id="pairCode"' in html


def test_residency() -> None:
    with pytest.raises(ValidationError):
        ChatRequest.model_validate(
            {
                "model": "auto",
                "messages": [{"role": "user", "content": "a"}],
                "routing": {"data_residency": "device_only"},
            }
        )


def test_connector() -> None:
    from connector import local_names

    assert local_names(
        [
            {"name": "ok:1b"},
            {"name": "bad", "remote_host": "example"},
            {"name": "test:cloud"},
        ]
    ) == ["ok:1b"]


async def test_socket_flow(db_url: str, tmp_path: Path) -> None:
    import asyncio
    import json
    import socket
    import ssl
    import subprocess
    from uuid import uuid4

    import httpx
    import uvicorn

    from connector import LOCAL, serve
    from connector import Direct as connect
    from llm_gateway.config import Settings
    from llm_gateway.main import create_app
    from llm_gateway.management import create_owner

    app = create_app(Settings(database_url=db_url, attempt_timeout=3))
    key = str(tmp_path / "key.pem")
    cert = str(tmp_path / "cert.pem")
    await asyncio.to_thread(
        subprocess.run,
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-days",
            "1",
            "-keyout",
            key,
            "-out",
            cert,
            "-subj",
            "/CN=localhost",
            "-addext",
            "subjectAltName=IP:127.0.0.1",
        ],
        check=True,
        capture_output=True,
    )
    tls = ssl.create_default_context(cafile=cert)
    server = uvicorn.Server(
        uvicorn.Config(
            app,
            ws="websockets-sansio",
            ssl_keyfile=key,
            ssl_certfile=cert,
            log_level="error",
        )
    )
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        host = "127.0.0.1:" + str(sock.getsockname()[1])
        running = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            async with (
                asyncio.timeout(12),
                httpx.AsyncClient(
                    base_url="https://" + host, verify=tls, trust_env=False
                ) as c,
            ):
                while not server.started:
                    await asyncio.sleep(0.01)
                secret = await create_owner(
                    app.state.sessions, uuid4().hex + "@mail.test", "lab"
                )
                token = (await c.post("/manage/login", json={"secret": secret})).json()[
                    "token"
                ]
                c.headers["Authorization"] = "Bearer " + token
                d = (await c.post("/manage/devices", json={"name": "mac"})).json()
                auth = (await c.post("/manage/pair", json={"code": d["code"]})).json()[
                    "token"
                ]
                path = "/manage/devices/" + d["id"]
                async with connect(
                    "wss://" + host + "/manage/connect",
                    ssl=tls,
                    additional_headers={"Authorization": "Bearer " + auth},
                    proxy=None,
                ) as ws:
                    await ws.send(json.dumps({"models": ["qwen:1b"]}))
                    assert json.loads(await ws.recv())["ready"]
                    assert (
                        await c.post(path + "/models", json={"name": "qwen:1b"})
                    ).is_error
                    mid = (
                        await c.post(
                            path + "/models",
                            json={"name": "qwen:1b", "allow_cloud_transit": True},
                        )
                    ).json()["id"]
                    aid = (
                        await c.post(
                            "/manage/apps",
                            json={
                                "name": "test",
                                "models": [mid, "mock/echo"],
                                "automatic": True,
                            },
                        )
                    ).json()["id"]
                    play = "/manage/apps/" + aid + "/play"
                    body = {
                        "model": mid,
                        "messages": [{"role": "user", "content": "hello"}],
                    }
                    req = asyncio.create_task(c.post(play, json=body))
                    frame = json.loads(await asyncio.wait_for(ws.recv(), 2))
                    assert frame["model"] == "qwen:1b" and "key" not in frame
                    await ws.send(json.dumps({"id": frame["id"], "content": "world"}))
                    assert (await req).json()["choices"][0]["message"][
                        "content"
                    ] == "world"
                for _ in range(50):
                    if not app.state.links:
                        break
                    await asyncio.sleep(0.01)
                assert (await c.post(play, json=body)).status_code == 503
                assert (
                    await c.post(play, json={**body, "model": "auto"})
                ).status_code == 503

                def mock(r: httpx.Request) -> httpx.Response:
                    if r.url.path == "/api/show":
                        return httpx.Response(
                            200, json={"capabilities": ["completion"]}
                        )
                    return httpx.Response(
                        200,
                        json={
                            "done": True,
                            "message": {"role": "assistant", "content": "simulated"},
                        },
                    )

                async with (
                    connect(
                        "wss://" + host + "/manage/connect",
                        ssl=tls,
                        additional_headers={"Authorization": "Bearer " + auth},
                        proxy=None,
                    ) as ws,
                    httpx.AsyncClient(
                        base_url=LOCAL, transport=httpx.MockTransport(mock)
                    ) as ollama,
                ):
                    task = asyncio.create_task(serve(ws, ollama, ["qwen:1b"], 1))
                    for _ in range(100):
                        if app.state.links:
                            break
                        await asyncio.sleep(0.01)
                    assert (await c.post(play, json=body)).json()["choices"][0][
                        "message"
                    ]["content"] == "simulated"
                    await ws.close()
                    await task
                for _ in range(50):
                    if not app.state.links:
                        break
                    await asyncio.sleep(0.01)
                async with connect(
                    "wss://" + host + "/manage/connect",
                    ssl=tls,
                    additional_headers={"Authorization": "Bearer " + auth},
                    proxy=None,
                ) as ws:
                    await ws.send(json.dumps({"models": ["qwen:1b"]}))
                    await ws.recv()
                    req = asyncio.create_task(
                        c.post(play, json={**body, "model": "auto"})
                    )
                    await asyncio.wait_for(ws.recv(), 2)
                    assert (await c.delete(path)).is_success
                    assert (await req).status_code == 503
                    await asyncio.wait_for(ws.wait_closed(), 2)
                assert (await c.post(play, json=body)).status_code == 403
        finally:
            server.should_exit = True
            await running


async def test_connector_boundary() -> None:
    import httpx
    import typer

    from connector import LOCAL, Job, infer, origin

    for bad in [
        "http://gateway.test",
        "https://user@gateway.test",
        "https://gateway.test/x",
    ]:
        with pytest.raises(typer.BadParameter):
            origin(bad)
    assert origin("https://gateway.test/") == "https://gateway.test"
    job = Job.model_validate(
        {
            "id": "a" * 32,
            "model": "small",
            "messages": [{"role": "user", "content": "sample"}],
            "temperature": None,
            "max_tokens": None,
        }
    )
    seen = []
    remote = True

    def ollama(r: httpx.Request) -> httpx.Response:
        assert (
            str(r.url).startswith(LOCAL + "/api/") and "authorization" not in r.headers
        )
        seen.append(r.url.path)
        if r.url.path == "/api/show":
            return httpx.Response(
                200,
                json={
                    "capabilities": ["completion"],
                    "remote_host": "remote" if remote else "",
                },
            )
        return httpx.Response(
            200, json={"done": True, "message": {"role": "assistant", "content": "ok"}}
        )

    async with httpx.AsyncClient(
        base_url=LOCAL, transport=httpx.MockTransport(ollama)
    ) as client:
        with pytest.raises(ValueError):
            await infer(client, job, [])
        assert not seen
        with pytest.raises(ValueError):
            await infer(client, job, ["small"])
        assert seen == ["/api/show"]
        remote = False
        assert (await infer(client, job, ["small"]))["content"] == "ok"
        assert seen == ["/api/show", "/api/show", "/api/chat"]


async def test_queued_revocation() -> None:
    import asyncio
    from unittest.mock import AsyncMock

    from fastapi import WebSocket

    from llm_gateway.hub import Link
    from llm_gateway.providers import ProviderFailure

    ws = AsyncMock(spec=WebSocket)
    link = Link(ws, Hello(models=["small"]))
    req = ChatRequest.model_validate(
        {"model": "auto", "messages": [{"role": "user", "content": "test"}]}
    )
    denied = False

    async def check() -> None:
        if denied:
            raise ProviderFailure("revalidation_failed", 403)

    async with link.slots:
        pending = asyncio.create_task(link.run("small", req, check))
        await asyncio.sleep(0)
        denied = True
    with pytest.raises(ProviderFailure):
        await pending
    ws.send_json.assert_not_awaited()
