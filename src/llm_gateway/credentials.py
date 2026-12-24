"""Workspace-bound Gemini credentials. Never cache or mutate shared settings."""

import base64
import os

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, SecretStr, field_validator
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from .config import Settings
from .reliability import Circuit, workspace_circuit
from .tenancy import authorize

router = APIRouter(prefix="/manage/credentials", tags=["Provider credentials"])


class Credential(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)
    key: SecretStr

    @field_validator("key")
    @classmethod
    def header(cls, value: SecretStr) -> SecretStr:
        raw = value.get_secret_value()
        if not 1 <= len(raw) <= 512 or not all(33 <= ord(c) <= 126 for c in raw):
            raise ValueError("Invalid provider credential")
        return value


def cipher(master: SecretStr) -> AESGCM:
    return AESGCM(base64.urlsafe_b64decode(master.get_secret_value()))


def binding(ws: str) -> bytes:
    return b"gateway:v1:gemini:" + ws.encode()


async def for_attempt(
    s: AsyncSession, app: str, settings: Settings, shared: Circuit
) -> tuple[Settings, Circuit]:
    row = (
        await s.execute(
            text("""SELECT a.workspace_id,c.version,c.ciphertext FROM config.applications a
        LEFT JOIN config.provider_credentials c ON c.workspace_id=a.workspace_id AND c.provider='gemini'
        WHERE a.id=:app"""),
            {"app": app},
        )
    ).first()
    if row and row.version is None:
        return settings, shared
    secret = None
    if row and row.ciphertext and settings.credential_master_key:
        blob = row.ciphertext
        try:
            value = cipher(settings.credential_master_key).decrypt(
                blob[:12], blob[12:], binding(row.workspace_id)
            )
            secret = SecretStr(value.decode("ascii"))
        except (InvalidTag, ValueError):
            pass  # The adapter rejects missing credentials before sending HTTP.
    return settings.model_copy(update={"gemini_api_key": secret}), workspace_circuit(
        row.workspace_id, row.version
    ) if row else shared


@router.get("/gemini")
async def status(request: Request) -> dict[str, object]:
    settings: Settings = request.app.state.settings
    async with request.app.state.sessions.begin() as s:
        ws = await authorize(s, request, minimum="admin")
        row = (
            await s.execute(
                text("""SELECT ciphertext IS NOT NULL AS saved,version,updated_at
            FROM config.provider_credentials WHERE workspace_id=:ws AND provider='gemini'"""),
                {"ws": ws},
            )
        ).first()
    source = "environment" if settings.gemini_api_key else "disabled"
    if row:
        source = "workspace" if row.saved else "disabled"
    return {
        "source": source,
        "storage_enabled": bool(settings.credential_master_key),
        "version": row.version if row else 0,
        "updated_at": row.updated_at if row else None,
    }


async def change(request: Request, key: SecretStr | None) -> dict[str, object]:
    async with request.app.state.sessions.begin() as s:
        ws = await authorize(s, request, minimum="admin")
        blob = None
        if key is not None:
            master = request.app.state.settings.credential_master_key
            if not master:
                raise HTTPException(503)
            nonce = os.urandom(12)
            blob = nonce + cipher(master).encrypt(
                nonce, key.get_secret_value().encode(), binding(ws)
            )
        version = await s.scalar(
            text("""INSERT INTO config.provider_credentials AS c(workspace_id,provider,ciphertext)
            VALUES(:ws,'gemini',:blob) ON CONFLICT(workspace_id,provider) DO UPDATE SET
            ciphertext=excluded.ciphertext,version=c.version+1,updated_at=now() RETURNING version"""),
            {"ws": ws, "blob": blob},
        )
    return {"source": "workspace" if key else "disabled", "version": version}


@router.put("/gemini")
async def replace(request: Request, body: Credential) -> dict[str, object]:
    return await change(request, body.key)


@router.delete("/gemini")
async def disable(request: Request) -> dict[str, object]:
    return await change(request, None)
