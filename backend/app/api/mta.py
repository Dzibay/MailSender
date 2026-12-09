"""Внутренний API для узлов KumoMTA: /api/mta/*. Доступ — только с общим секретом MTA_SECRET."""
import hmac

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, Field

from app import mta
from app.config import settings


def require_mta(authorization: str = Header(default="")) -> None:
    scheme, _, token = authorization.partition(" ")
    if (not settings.mta_secret or scheme.lower() != "bearer"
            or not hmac.compare_digest(token.strip().encode(), settings.mta_secret.encode())):
        raise HTTPException(status_code=401, detail="unauthorized")


router = APIRouter(prefix="/mta", tags=["mta"], dependencies=[Depends(require_mta)])


class AuthIn(BaseModel):
    username: str = Field(max_length=200)
    password: str = Field(max_length=200)
    ip: str = Field(default="", max_length=64)
    node: str = Field(default="", max_length=100)


@router.post("/auth")
def auth(body: AuthIn) -> dict:
    return mta.smtp_auth(body.username, body.password, body.ip, body.node)


class RelayIn(BaseModel):
    id: str = Field(pattern=r"^msg_[0-9a-zA-Z_-]{1,80}$")
    org: int
    stream: str = Field(default="transactional", pattern="^[a-z_]{1,20}$")
    cred: str | None = Field(default=None, max_length=20)
    pch_tags: str | None = Field(default=None, max_length=2000)
    pch_metadata: str | None = Field(default=None, max_length=20_000)
    recipient: str = Field(min_length=3, max_length=320)
    content: str = Field(max_length=30_000_000)


@router.post("/relay")
def relay(body: RelayIn) -> dict:
    """Общий узел передаёт письмо клиента с личным сервером (принятое по SMTP) — см. relay в init.lua."""
    return mta.relay(body.model_dump())


class AdmitIn(BaseModel):
    org: int
    stream: str = Field(default="transactional", max_length=20)
    content: str = Field(default="", max_length=12_000_000)


@router.post("/admit")
def admit(body: AdmitIn) -> dict:
    return mta.admit(body.org, body.stream, body.content)


@router.get("/dkim")
def dkim(domain: str) -> dict:
    return mta.dkim(domain[:253])


@router.get("/config")
def config(node: str, version: str = "") -> dict:
    return mta.node_config(node[:100], version)


@router.get("/suppressed")
def suppressed(org: int, stream: str, email: str) -> dict:
    """Lua-хук RCPT TO: отклонить адрес при приёме по SMTP, если он в списке подавления клиента."""
    return {"suppressed": mta.is_suppressed(org, stream[:20], email[:320])}


@router.post("/events")
def events(records: list[dict]) -> dict:
    return mta.ingest_events(records[:1000])
