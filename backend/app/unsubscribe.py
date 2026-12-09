"""Отписка в один клик (RFC 8058).

В массовые письма без своего unsubscribe_url ставим
  List-Unsubscribe: <https://pochtar.org/api/u/<токен>>
  List-Unsubscribe-Post: List-Unsubscribe=One-Click
POST на этот адрес (так делают Gmail, Mail.ru, Яндекс) — отписка сразу.
GET (человек открыл ссылку) — переадресация на страницу /u/<токен> с кнопкой.
Токен — public_id письма + подпись HMAC, поэтому таблица токенов не нужна.
"""
import hashlib
import hmac

from app.config import settings
from app.db import pool
from app.errors import DomainError
from app import stats, suppressions, webhooks


def _key() -> bytes:
    base = settings.token_encrypt_secret or settings.admin_password or "pochtar"
    return hashlib.sha256(b"pochtar-unsubscribe:" + base.encode()).digest()


def make_token(public_id: str) -> str:
    sig = hmac.new(_key(), public_id.encode(), hashlib.sha256).hexdigest()[:20]
    return f"{public_id.removeprefix('msg_')}.{sig}"


def url_for(public_id: str) -> str:
    return f"{settings.base_url}/api/u/{make_token(public_id)}"


def _message(token: str) -> dict:
    raw, _, sig = token.partition(".")
    public_id = "msg_" + raw
    if not raw or not hmac.compare_digest(sig, make_token(public_id).partition(".")[2]):
        raise DomainError("not_found", 404)
    with pool.connection() as conn:
        msg = conn.execute(
            """SELECT m.id, m.public_id, m.org_id, m.to_email, m.from_domain, m.stream, m.tags, m.metadata,
                      o.name AS org_name
               FROM messages m JOIN organizations o ON o.id = m.org_id WHERE m.public_id = %s""",
            (public_id,)).fetchone()
    if msg is None:
        raise DomainError("not_found", 404)
    return msg


def _mask(email: str) -> str:
    local, _, domain = email.partition("@")
    return (local[:2] + "•••" if len(local) > 2 else local[:1] + "•••") + "@" + domain


def info(token: str) -> dict:
    msg = _message(token)
    with pool.connection() as conn:
        done = conn.execute("SELECT 1 FROM suppressions WHERE org_id = %s AND lower(email) = lower(%s) "
                            "AND scope IN ('bulk', 'all')", (msg["org_id"], msg["to_email"])).fetchone() is not None
    return {"brand": msg["from_domain"], "org": msg["org_name"], "email": _mask(msg["to_email"]),
            "unsubscribed": done}


def unsubscribe(token: str) -> dict:
    msg = _message(token)
    with pool.connection() as conn, conn.transaction():
        if suppressions.add(conn, msg["org_id"], msg["to_email"], "bulk", "unsubscribe",
                            f"письмо {msg['public_id']}", msg["id"]):
            conn.execute("INSERT INTO message_events (message_id, org_id, type) VALUES (%s, %s, 'unsubscribed')",
                         (msg["id"], msg["org_id"]))
            stats.bump(conn, msg["org_id"], msg["stream"], "unsubscribed")
            webhooks.emit(conn, msg["org_id"], "unsubscribed", msg)
    return {"ok": True, "brand": msg["from_domain"]}
