"""Публичный API отправки для клиентов: /api/v1/* (снаружи — https://api.pochtar.org/v1/*).
Авторизация: Authorization: Bearer pch_<prefix>_<secret>."""
from fastapi import APIRouter, Header, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, EmailStr, Field

from app import credentials, sending


def _key(authorization: str, request: Request, scope: str) -> dict:
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer":
        token = request.headers.get("x-pochtar-key", "")
    ip = request.client.host if request.client else ""
    return credentials.verify_api_key(token.strip(), ip, scope)


router = APIRouter(prefix="/v1", tags=["public"])


class Party(BaseModel):
    email: EmailStr
    name: str = Field(default="", max_length=200)
    variables: dict = Field(default_factory=dict)   # свои переменные получателя для шаблона


class Track(BaseModel):
    opens: bool = False
    clicks: bool = False


class MessageIn(BaseModel):
    stream: str = Field(default="", max_length=20)
    from_: Party = Field(alias="from")
    to: list[Party] = Field(min_length=1, max_length=sending.MAX_RECIPIENTS)
    reply_to: EmailStr | None = None
    subject: str = Field(default="", max_length=998)   # не нужна, если указан template
    html: str = Field(default="", max_length=5_000_000)
    text: str = Field(default="", max_length=5_000_000)
    headers: dict[str, str] = Field(default_factory=dict, max_length=20)
    tags: list[str] = Field(default_factory=list, max_length=10)
    metadata: dict = Field(default_factory=dict)
    unsubscribe_url: str | None = Field(default=None, max_length=2000)
    template: str | None = Field(default=None, max_length=64)       # slug или номер шаблона
    template_version: int | None = Field(default=None, ge=1)
    variables: dict = Field(default_factory=dict)                     # общие переменные
    send_at: str | None = Field(default=None, max_length=40)        # ISO 8601 или "optimal"
    track: Track = Field(default_factory=lambda: Track())

    def payload(self) -> dict:
        data = self.model_dump()
        data["from"] = data.pop("from_")
        return data


@router.post("/messages", status_code=202)
def send(body: MessageIn, request: Request, authorization: str = Header(default=""),
         idempotency_key: str = Header(default="")) -> JSONResponse:
    auth = _key(authorization, request, "send")
    results = sending.send_message(auth, body.payload(), idempotency_key)
    # один получатель — как в контракте {"id","status"}; несколько — список
    if len(results) == 1:
        content = {k: v for k, v in results[0].items() if k != "to"}
    else:
        content = {"messages": results}
    return JSONResponse(status_code=202, content=content)


@router.get("/messages/{public_id}")
def status(public_id: str, request: Request, authorization: str = Header(default="")) -> dict:
    auth = _key(authorization, request, "read")
    msg = sending.get_message(public_id, auth["org_id"])
    return {
        "id": msg["public_id"], "status": msg["status"], "to": msg["to_email"], "from": msg["from_email"],
        "subject": msg["subject"], "stream": msg["stream"], "tags": msg["tags"], "metadata": msg["metadata"],
        "created_at": msg["created_at"].isoformat(), "last_response": msg["last_response"],
        "send_at": msg["send_at"].isoformat() if msg.get("send_at") else None,
        "opened_at": msg["opened_at"].isoformat() if msg.get("opened_at") else None,
        "clicked_at": msg["clicked_at"].isoformat() if msg.get("clicked_at") else None,
        "events": [{"type": e["type"], "response": e["response"], "occurred_at": e["occurred_at"].isoformat()}
                   for e in msg["events"]],
    }
