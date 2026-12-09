"""Сессии кабинета: Bearer uid.exp.hmac(uid.exp.session_mark).
session_mark пользователя меняется при смене пароля → все старые сессии перестают работать."""
import hashlib
import hmac
import time

from fastapi import Header, HTTPException

from app.auth import _secret as _admin_secret
from app.config import settings
from app.db import pool


def _secret() -> bytes:
    if settings.web_session_secret:
        return settings.web_session_secret.encode()
    return hashlib.sha256(b"mailsender-web:" + _admin_secret()).digest()


def _sign(uid: int, exp: int, mark: str) -> str:
    return hmac.new(_secret(), f"{uid}.{exp}.{mark}".encode(), hashlib.sha256).hexdigest()


def make_session(uid: int, mark: str) -> str:
    exp = int(time.time()) + settings.web_session_ttl_days * 86400
    return f"{uid}.{exp}.{_sign(uid, exp, mark)}"


def verify_session(token: str) -> int | None:
    parts = token.strip().split(".")
    if len(parts) != 3 or not parts[0].isdigit() or not parts[1].isdigit():
        return None
    uid, exp = int(parts[0]), int(parts[1])
    if exp <= time.time():
        return None
    with pool.connection() as conn:
        row = conn.execute("SELECT session_mark, blocked_at FROM users WHERE id = %s", (uid,)).fetchone()
    if row is None or row["blocked_at"] is not None:
        return None
    return uid if hmac.compare_digest(parts[2], _sign(uid, exp, row["session_mark"])) else None


def make_ticket(uid: int, mark: str, purpose: str = "2fa", ttl: int = 900) -> str:
    """Короткий билет между шагами входа (пароль принят → ждём код). Не является сессией."""
    exp = int(time.time()) + ttl
    sig = hmac.new(_secret(), f"{purpose}.{uid}.{exp}.{mark}".encode(), hashlib.sha256).hexdigest()
    return f"{purpose}.{uid}.{exp}.{sig}"


def verify_ticket(ticket: str, purpose: str = "2fa") -> int | None:
    parts = ticket.strip().split(".")
    if len(parts) != 4 or parts[0] != purpose or not parts[1].isdigit() or not parts[2].isdigit():
        return None
    uid, exp = int(parts[1]), int(parts[2])
    if exp <= time.time():
        return None
    with pool.connection() as conn:
        row = conn.execute("SELECT session_mark, blocked_at FROM users WHERE id = %s", (uid,)).fetchone()
    if row is None or row["blocked_at"] is not None:
        return None
    good = hmac.new(_secret(), f"{purpose}.{uid}.{exp}.{row['session_mark']}".encode(), hashlib.sha256).hexdigest()
    return uid if hmac.compare_digest(parts[3], good) else None


def require_web_user(authorization: str = Header(default="")) -> int:
    scheme, _, token = authorization.partition(" ")
    uid = verify_session(token) if scheme.lower() == "bearer" else None
    if uid is None:
        raise HTTPException(status_code=401, detail="unauthorized")
    return uid
