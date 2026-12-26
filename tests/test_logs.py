from uuid import uuid4

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from llm_gateway.config import Settings
from llm_gateway.main import create_app
from llm_gateway.management import create_owner


async def test_append_only(db_url: str) -> None:
    app = create_app(Settings(database_url=db_url))
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test/manage/"
        ) as c,
    ):
        factory = app.state.sessions
        secret = await create_owner(factory, uuid4().hex + "@example.org", "example")
        token = (await c.post("login", json={"secret": secret})).json()["token"]
        c.headers["Authorization"] = "Bearer " + token
        path = "logs?category=security"
        r = await c.get(path)
        assert r.status_code == 200 and "login" in r.text and token not in r.text
        event = r.json()["events"][0]
        for sql in (
            "UPDATE operational.audit_events SET action='edited'",
            "DELETE FROM operational.audit_events",
        ):
            with pytest.raises(DBAPIError):
                async with factory.begin() as s:
                    await s.execute(text(sql + " WHERE id=:id"), {"id": event["id"]})
        assert (await c.get("logs/export?category=security")).status_code == 200
        assert "/logs/export" in (await c.get("logs?category=audit")).text
        assert (await c.get("logs?category=infrastructure")).status_code == 400
        from llm_gateway.maintenance import prune_audit

        async with factory.begin() as s:
            await s.execute(
                text("""INSERT INTO operational.audit_events(workspace_id,actor_id,actor_role,category,action,request_id,created_at)
            VALUES(:ws,'operator','operator','audit','test','test',now()-interval '91 days')"""),
                {"ws": event["workspace_id"]},
            )
        assert await prune_audit(factory, workspace=event["workspace_id"]) == 1
        assert (
            await prune_audit(factory, workspace=event["workspace_id"], apply=True) == 1
        )
        assert await prune_audit(factory, workspace=event["workspace_id"]) == 0
        assert "login" in (await c.get(path)).text
