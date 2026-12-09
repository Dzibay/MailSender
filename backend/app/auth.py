"""Админка владельца платформы: пароль из .env, токен exp.hmac (Bearer)."""
import hashlib
import hmac
import time

from fastapi import Header, HTTPException

from app.config import settings
from app.errors import DomainError
from app.ratelimit import RateLimiter

_login_fails = RateLimiter(max_hits=8, window_sec=600)


def _secret() -> bytes:
    if settings.admin_token_secret:
        return settings.admin_token_secret.encode()
    return hashlib.sha256(f"mailsender-admin:{settings.admin_password}".encode()).digest()


def login(password: str, ip: str) -> str:
    if not settings.admin_password:
        raise DomainError("admin_off", 503)
    if not _login_fails.allow(ip or "-"):   # лимит до проверки: после 8 попыток пароль не проверяется
        raise DomainError("too_many", 429)
    if hmac.compare_digest(password.encode(), settings.admin_password.encode()):
        return make_token()
    raise DomainError("password", 401)


def make_token() -> str:
    exp = int(time.time()) + settings.admin_token_ttl_hours * 3600
    return f"{exp}.{hmac.new(_secret(), str(exp).encode(), hashlib.sha256).hexdigest()}"


def verify_token(token: str) -> bool:
    exp, _, sig = token.partition(".")
    if not exp.isdigit() or not sig:
        return False
    good = hmac.new(_secret(), exp.encode(), hashlib.sha256).hexdigest()
    return hmac.compare_digest(sig, good) and int(exp) > time.time()


def require_admin(authorization: str = Header(default="")) -> None:
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not verify_token(token.strip()):
        raise HTTPException(status_code=401, detail="unauthorized")
