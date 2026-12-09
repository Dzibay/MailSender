"""Личный кабинет клиента: /api/web/*"""
from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, EmailStr, Field

from app import accounts
from app.errors import DomainError
from app.ratelimit import RateLimiter
from app.settings_store import get_setting
from app.web_auth import require_web_user

router = APIRouter(prefix="/web", tags=["web"])
_login_limit = RateLimiter(max_hits=10, window_sec=600)
_register_limit = RateLimiter(max_hits=5, window_sec=3600)


def _ip(request: Request) -> str:
    return request.client.host if request.client else "-"


class LoginIn(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=200)


class RegisterIn(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=200)
    org_name: str = Field(min_length=2, max_length=120)
    website: str = ""   # honeypot: скрытое поле, люди его не заполняют


@router.post("/login")
def login(body: LoginIn, request: Request) -> dict:
    if not _login_limit.allow(_ip(request)):
        raise DomainError("too_many", 429)
    return {"token": accounts.login(body.email, body.password)}


@router.post("/register")
def register(body: RegisterIn, request: Request) -> dict:
    if get_setting("registration_open") != "1":
        raise DomainError("registration_closed", 403)
    if body.website.strip():
        return {"ok": True}
    if not _register_limit.allow(_ip(request)):
        raise DomainError("too_many", 429)
    accounts.create_account(body.email, body.password, body.org_name)
    return {"token": accounts.login(body.email, body.password)}


@router.get("/me")
def me(user_id: int = Depends(require_web_user)) -> dict:
    return accounts.profile(user_id)
