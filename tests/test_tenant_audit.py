from uuid import uuid4

from httpx import ASGITransport, AsyncClient

from llm_gateway.config import Settings
from llm_gateway.main import create_app
from llm_gateway.management import create_owner


async def test_viewer_permissions(db_url: str) -> None:
    app = create_app(Settings(database_url=db_url))
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
    ):

        async def account() -> tuple[str, dict[str, str]]:
            email = uuid4().hex + "@example.com"
            secret = await create_owner(app.state.sessions, email, uuid4().hex)
            result = await client.post("/manage/login", json={"secret": secret})
            assert result.status_code == 200
            return email, {"Authorization": "Bearer " + result.json()["token"]}

        _, owner = await account()
        email, viewer = await account()
        wrong_email, wrong = await account()
        client.headers.update(owner)
        me = (await client.get("/manage/me")).json()
        assert me["role"] == "owner"
        ws = me["workspace_id"]
        original = (await client.get("/manage/me", headers=viewer)).json()[
            "workspace_id"
        ]
        switch = f"/manage/workspaces/{ws}/switch"
        assert (await client.post(switch, headers=viewer)).status_code in (403, 404)
        invitation = await client.post(
            "/manage/invitations", json={"email": email, "role": "viewer"}
        )
        assert invitation.status_code == 200
        code = {"code": invitation.json()["code"]}
        accept = "/manage/invitations/accept"
        assert (await client.post(accept, json=code, headers=wrong)).status_code in (
            400,
            403,
            404,
        )
        assert (await client.post(accept, json=code, headers=viewer)).status_code == 200
        assert (await client.post(accept, json=code, headers=viewer)).status_code in (
            400,
            403,
            404,
            409,
        )
        assert (await client.get("/manage/me", headers=viewer)).json()[
            "workspace_id"
        ] == original
        body = {"name": uuid4().hex, "models": ["mock/echo"]}
        created = await client.post("/manage/apps", json=body)
        path = "/manage/apps/" + created.json()["id"]
        assert (
            await client.post(path + "/keys", json={"name": "primary"})
        ).status_code == 200
        chat = {"model": "mock/echo", "messages": [{"role": "user", "content": "ping"}]}
        assert (await client.post(path + "/play", json=chat)).status_code == 200
        data = await client.post(
            path + "/datasets",
            json={
                "name": "test",
                "cases": [
                    {
                        "id": "sample",
                        "prompt": "ping",
                        "expected": "ping",
                        "evaluator": "exact",
                    }
                ],
            },
        )
        export = path + "/datasets/" + data.json()["id"] + "/export"
        full = (await client.get(path + "/overview")).json()
        assert full["keys"] and full["requests"]
        client.headers.update(viewer)
        assert (await client.post(switch)).status_code == 200
        me = (await client.get("/manage/me")).json()
        assert me["role"] == "viewer" and me["workspace_id"] == ws
        redacted = (await client.get(path + "/overview")).json()
        assert redacted["keys"] == [] and redacted["requests"] == []
        for route, payload in (
            ("/manage/apps", body),
            (path + "/keys", {"name": "blocked"}),
            (path + "/play", chat),
            ("/manage/devices", {"name": "blocked"}),
            ("/manage/invitations", {"email": wrong_email, "role": "admin"}),
        ):
            assert (await client.post(route, json=payload)).status_code == 403
        assert (await client.get(export)).status_code == 403
        assert (await client.put(path, json=body)).status_code == 403
        assert (
            await client.delete(path + "/keys/" + full["keys"][0]["id"])
        ).status_code == 403
        assert (await client.get(path + "/overview", headers=owner)).json()[
            "keys"
        ] == full["keys"]

        assert (await client.get("/manage/members")).status_code == 403
        assert (await client.get("/manage/devices")).status_code == 403
        assert (
            await client.get("/manage/apps", headers={"x-workspace-id": original})
        ).status_code == 409
        members = (await client.get("/manage/members", headers=owner)).json()["members"]
        target = next(m["id"] for m in members if m["email"] == email)
        principal = next(m["id"] for m in members if m["role"] == "owner")
        member = f"/manage/members/{target}"
        assert (await client.put(member, json={"role": "admin"})).status_code == 403
        assert (
            await client.put(member, headers=owner, json={"role": "admin"})
        ).status_code == 200
        assert (await client.delete(f"/manage/members/{principal}")).status_code == 403
        assert (
            await client.post(
                "/manage/invitations", json={"role": "admin", "email": wrong_email}
            )
        ).status_code == 403
        pending = await client.post(
            "/manage/invitations", json={"role": "developer", "email": wrong_email}
        )
        assert pending.status_code == 200
        pairing = await client.post("/manage/devices", json={"name": "Pending device"})
        assert pairing.status_code == 200
        issued = await client.post(path + "/keys", json={"name": "delegated"})
        delegated = {"Authorization": "Bearer " + issued.json()["key"]}
        assert (
            await client.post("/v1/chat/completions", json=chat, headers=delegated)
        ).status_code == 200
        assert (
            await client.put(member, headers=owner, json={"role": "viewer"})
        ).status_code == 200
        assert (
            await client.post("/v1/chat/completions", json=chat, headers=delegated)
        ).status_code == 401
        assert (
            await client.post(
                accept, json={"code": pending.json()["code"]}, headers=wrong
            )
        ).status_code == 404
        assert (await client.get("/manage/members")).status_code == 403
        redeemed = await client.post(
            "/manage/pair", json={"code": pairing.json()["code"]}
        )
        assert redeemed.status_code == 401
        assert (await client.delete(member, headers=owner)).status_code == 200
        assert (await client.get("/manage/me")).status_code == 401
