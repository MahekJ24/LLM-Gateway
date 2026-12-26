"""Distributed request admission. Redis only receives opaque IDs and numeric limits."""

import asyncio
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field
from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from .registry import digest
from .routing import Rejected


class Limits(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    rpm: int | None = Field(None, ge=1, le=10**9)
    tpm: int | None = Field(None, ge=1, le=10**9)
    concurrency: int | None = Field(None, ge=1, le=10**6)


async def rules(s: AsyncSession, key: str) -> dict[str, Limits]:
    row = (
        await s.execute(
            text("""SELECT w.id,w.traffic,a.id,a.traffic,r.public_id,r.traffic
        FROM config.api_keys k JOIN config.applications a ON a.id=k.application_id
        LEFT JOIN config.workspaces w ON w.id=a.workspace_id
        JOIN config.api_keys r ON r.public_id=coalesce(k.quota_root,k.public_id)
        AND r.application_id=k.application_id WHERE k.key_hash=:h"""),
            {"h": digest(key)},
        )
    ).first()
    if not row:
        raise Rejected(503, "traffic_unavailable")
    try:
        return {
            level + ":" + str(row[i]): Limits.model_validate(row[i + 1])
            for i, level in ((0, "workspace"), (2, "application"), (4, "key"))
            if row[i] is not None and row[i + 1] != {}
        }
    except ValueError:
        raise Rejected(503, "traffic_unavailable") from None


# Use Redis time for every worker. Validate every scope before spending any credits.
# A balance is measured in units * 60000, so millisecond refill is integral.
ADMIT = """
local clock = redis.call('TIME')
local now = clock[1]*1000 + math.floor(clock[2]/1000)
local costs = {tonumber(ARGV[2]), tonumber(ARGV[3])}
local changes = {}
for i=1,#KEYS,2 do
    local offset = 3 + (i-1)/2*3
    local data = redis.call('HMGET', KEYS[i], 'r','t','at','rpm','tpm')
    local elapsed = math.max(0,now-tonumber(data[3] or now))
    local balance = {}
    for j=1,2 do
        local limit = tonumber(ARGV[offset+j])
        local previous = tonumber(data[3+j] or limit)
        if previous==0 then data[j]=false end
        local refill = math.min(limit,previous)
        local available = math.min(limit*60000,tonumber(data[j] or limit*60000)+elapsed*refill)
        if limit>0 and available < costs[j]*60000 then return j end
        balance[j] = limit>0 and available-costs[j]*60000 or 0
    end
    local cap=tonumber(ARGV[offset+3])
    if cap>0 then
        redis.call('ZREMRANGEBYSCORE',KEYS[i+1],'-inf',now)
        if not redis.call('ZSCORE',KEYS[i+1],ARGV[1]) and redis.call('ZCARD',KEYS[i+1])>=cap then return 3 end
    end
    changes[i]={balance[1],balance[2],ARGV[offset+1],ARGV[offset+2],cap}
end
for i=1,#KEYS,2 do
    local c=changes[i]
    redis.call('HSET',KEYS[i],'r',c[1],'t',c[2],'at',now,'rpm',c[3],'tpm',c[4])
    redis.call('PEXPIRE',KEYS[i],120000)
    if c[5]>0 then
        redis.call('ZADD',KEYS[i+1],now+360000,ARGV[1])
        redis.call('PEXPIRE',KEYS[i+1],361000)
    end
end
return 0
"""


async def evaluate(client: Redis, *args: str | int) -> int:
    # redis-py 6 does not type execute_command. Only integer Lua replies are valid.
    reply: object = await client.execute_command("EVAL", *args)  # type: ignore[no-untyped-call]
    if type(reply) is not int or reply not in (0, 1, 2, 3):
        raise ValueError("Unexpected traffic response")
    return reply


class Lease:
    def __init__(self, client: Redis | None):
        self.client = client
        self.member = uuid4().hex
        self.slots: set[str] = set()
        self.charged: set[str] = set()

    async def acquire(self, limits: dict[str, Limits], tokens: int) -> None:
        if not limits:
            return
        if self.client is None:
            raise Rejected(503, "traffic_unavailable")
        keys = []
        args = []
        for scope, rule in limits.items():
            base = "gateway:traffic:v1:" + scope
            keys.extend([base, base + ":active"])
            args.extend([rule.rpm or 0, rule.tpm or 0, rule.concurrency or 0])
            if rule.concurrency:
                self.slots.add(base + ":active")
        try:
            async with asyncio.timeout(1):
                code = await evaluate(
                    self.client,
                    ADMIT,
                    len(keys),
                    *keys,
                    self.member,
                    int(not self.charged),
                    tokens,
                    *args,
                )
        except (RedisError, OSError, TimeoutError, ValueError):
            raise Rejected(503, "traffic_unavailable") from None
        if code:
            raise Rejected(
                429,
                {
                    1: "request_rate_limited",
                    2: "token_rate_limited",
                    3: "concurrency_limited",
                }[code],
            )
        self.charged.update(limits)

    async def release(self) -> None:
        if self.slots and self.client is not None:
            try:
                async with asyncio.timeout(1):
                    await evaluate(
                        self.client,
                        "for _,k in ipairs(KEYS) do redis.call('ZREM',k,ARGV[1]) end return 1",
                        len(self.slots),
                        *self.slots,
                        self.member,
                    )
            except (RedisError, OSError, TimeoutError, ValueError):
                # Expiry outlives the maximum 300 second gateway deadline.
                pass
