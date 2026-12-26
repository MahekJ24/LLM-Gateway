from uuid import uuid4

from httpx import ASGITransport, AsyncClient

from llm_gateway.config import Settings
from llm_gateway.main import create_app
from llm_gateway.management import create_owner
from llm_gateway.registry import digest


async def test_log_boundaries(db_url: str) -> None:
    app = create_app(Settings(database_url=db_url))
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
    ):
        private: list[str] = []

        async def account() -> tuple[str, dict[str, str]]:
            email = uuid4().hex + "@example.com"
            secret = await create_owner(app.state.sessions, email, uuid4().hex)
            login = await client.post("/manage/login", json={"secret": secret})
            assert login.status_code == 200
            token = login.json()["token"]
            private.extend([secret, token, digest(secret), digest(token)])
            return email, {"Authorization": "Bearer " + token}

        owner_email, owner = await account()
        _, foreign = await account()
        ws = (await client.get("/manage/me", headers=owner)).json()["workspace_id"]
        path = "/manage/logs"
        export = path + "/export?category=audit"
        assert (await client.get(path + "?category=audit")).status_code == 401
        actors = {"owner": owner}
        emails = {"owner": owner_email}
        for role in ("admin", "developer", "viewer"):
            email, auth = await account()
            actors[role] = auth
            emails[role] = email
            invitation = await client.post(
                "/manage/invitations",
                headers=owner,
                json={"email": email, "role": role},
            )
            code = invitation.json()["code"]
            private.extend([code, digest(code)])
            assert (
                await client.post(
                    "/manage/invitations/accept", headers=auth, json={"code": code}
                )
            ).status_code == 200
            assert (
                await client.post(f"/manage/workspaces/{ws}/switch", headers=auth)
            ).status_code == 200
        members = (await client.get("/manage/members", headers=owner)).json()["members"]
        uids = {
            role: next(row["id"] for row in members if row["email"] == email)
            for role, email in emails.items()
        }
        created = await client.post(
            "/manage/apps",
            headers=owner,
            json={"name": uuid4().hex, "models": ["mock/echo"]},
        )
        aid = created.json()["id"]
        issued = await client.post(
            f"/manage/apps/{aid}/keys",
            headers=actors["developer"],
            json={"name": "test"},
        )
        key = issued.json()["key"]
        prompt = uuid4().hex
        private.extend([key, digest(key), prompt])
        result = await client.post(
            "/v1/chat/completions",
            headers={"Authorization": "Bearer " + key},
            json={
                "model": "mock/echo",
                "messages": [{"role": "user", "content": prompt}],
            },
        )
        assert result.status_code == 200
        rid = result.headers["x-request-id"]

        for role in ("owner", "admin"):
            result = await client.put(
                f"/manage/budgets/application/{aid}",
                headers=actors[role],
                json={"mode": "soft", "limit_usd": "1.00"},
            )
            assert result.status_code == 200

        def redacted(content: str) -> None:
            if any(secret in content for secret in private):
                raise AssertionError("Log contains sensitive content")

        requests = await client.get(
            path, params={"category": "requests"}, headers=owner
        )
        assert requests.status_code == 200 and rid in requests.text
        redacted(requests.text)
        assert (
            await client.get(
                path, headers=actors["viewer"], params={"category": "requests"}
            )
        ).status_code == 403
        for headers, expected in ((foreign, 0), (actors["viewer"], 1)):
            summary = await client.get(
                path, params={"category": "summary"}, headers=headers
            )
            assert summary.status_code == 200
            assert summary.json()["events"] == [{"requests": expected, "failures": 0}]
        await client.post(
            "/v1/chat/completions",
            headers={"Authorization": "Bearer " + key},
            json={
                "model": "mock/echo",
                "messages": [{"role": "user", "content": prompt}],
            },
        )
        page = (
            await client.get(path + "?category=requests&limit=1", headers=owner)
        ).json()
        assert page["next"]
        older = (
            await client.get(
                path + "?category=requests&limit=1&before=" + str(page["next"]),
                headers=owner,
            )
        ).json()
        assert older["events"][0]["request_id"] == rid and not older["next"]
        for role, headers in actors.items():
            response = await client.get(export, headers=headers)
            redacted(response.text)
            if role == "owner":
                assert response.status_code == 200 and response.json()
            else:
                assert response.status_code == 403
            for category in ("audit", "security", "operations", "finance"):
                listing = await client.get(
                    path, params={"category": category}, headers=headers
                )
                redacted(listing.text)
                if (
                    role == "viewer"
                    and category != "security"
                    or role == "developer"
                    and category in ("audit", "finance")
                ):
                    assert listing.status_code == 403
                    continue
                assert listing.status_code == 200
                events = listing.json()["events"]
                assert isinstance(events, list)
                assert all(event["workspace_id"] == ws for event in events)
                if role in ("admin", "developer"):
                    assert all(event["actor_role"] != "owner" for event in events)
                if category == "operations":
                    assert any(
                        event["actor_id"] == uids["developer"]
                        and "/keys" in event["action"]
                        for event in events
                    )
                if category == "finance":
                    assert any(event["actor_id"] == uids["admin"] for event in events)
                if category == "audit" and role == "owner":
                    assert any(event["actor_role"] == "owner" for event in events)
                if category == "audit" and role == "admin":
                    assert events
                if category == "security" and role != "owner":
                    assert events
                    assert all(event["actor_id"] == uids[role] for event in events)
        for category in ("audit", "security", "operations", "finance", "requests"):
            listing = await client.get(
                path, params={"category": category}, headers=foreign
            )
            assert listing.status_code == 200
            assert all(
                value not in listing.text for value in (aid, ws, rid, *uids.values())
            )
            redacted(listing.text)
        dataset = (
            await client.post(
                f"/manage/apps/{aid}/datasets",
                headers=owner,
                json={
                    "name": "sample",
                    "cases": [
                        {
                            "id": "one",
                            "prompt": prompt,
                            "expected": "x",
                            "evaluator": "exact",
                        }
                    ],
                },
            )
        ).json()
        assert (
            await client.get(
                f"/manage/apps/{aid}/datasets/" + dataset["id"] + "/export",
                headers=actors["developer"],
            )
        ).status_code == 200
        trail = await client.get(path + "?category=audit", headers=owner)
        assert "/datasets/{did}/export" in trail.text
        redacted(trail.text)
        from llm_gateway.accounting import financial_access

        for role in ("developer", "owner"):
            report_key = (
                await client.post(
                    f"/manage/apps/{aid}/keys",
                    headers=actors[role],
                    json={"name": "report", "scopes": ["requests"]},
                )
            ).json()["key"]
            report = (
                await client.get(
                    "/v1/requests", headers={"Authorization": "Bearer " + report_key}
                )
            ).json()
            async with app.state.sessions.begin() as s:
                assert await financial_access(s, report_key) == (role == "owner")
            assert report["items"]
            if role == "developer":
                assert all(
                    a["pricing_version"] is None
                    for item in report["items"]
                    for a in item["attempts"]
                )
