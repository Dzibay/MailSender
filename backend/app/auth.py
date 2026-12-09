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


def login(password: str, ip: str) -> dict:
    """{token} — вошёл; {two_factor, ticket} — задан admin_email: код ушёл на почту, дальше login_2fa."""
    from app import codes, system_mail
    from app.settings_store import setting_or_env

    if not settings.admin_password:
        raise DomainError("admin_off", 503)
    if not _login_fails.allow(ip or "-"):   # лимит до проверки: после 8 попыток пароль не проверяется
        raise DomainError("too_many", 429)
    if not hmac.compare_digest(password.encode(), settings.admin_password.encode()):
        raise DomainError("password", 401)
    email = setting_or_env("admin_email")
    if not email or not system_mail.configured():
        return {"token": make_token()}   # без почты 2FA невозможна — вход только по паролю
    try:
        code = codes.issue(None, "admin_login")
    except DomainError:
        code = ""   # прошлый код ещё действует
    if code and not system_mail.send_code(email, code, "admin_login"):
        raise DomainError("mail_off", 503)
    exp = int(time.time()) + 900
    return {"two_factor": True, "ticket": f"{exp}.{_sig('2fa.' + str(exp))}"}


def login_2fa(ticket: str, code: str, ip: str) -> str:
    from app import codes

    if not _login_fails.allow(ip or "-"):
        raise DomainError("too_many", 429)
    exp, _, sig = ticket.partition(".")
    if not exp.isdigit() or int(exp) <= time.time() or not hmac.compare_digest(sig, _sig("2fa." + exp)):
        raise DomainError("ticket_expired", 401)
    codes.check(None, "admin_login", code)
    return make_token()


def _sig(value: str) -> str:
    return hmac.new(_secret(), value.encode(), hashlib.sha256).hexdigest()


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
