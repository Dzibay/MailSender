"""Личный кабинет клиента: /api/web/*
Всё про организацию — под /web/orgs/{org_id}/…, доступ по роли участника (members.require_role)."""
from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, EmailStr, Field

from app import accounts, audit, billing, credentials, domains, members, preflight, scheduling, sending, stats, suppressions, templates, webhooks
from app.db import pool
from app.errors import DomainError
from app.ratelimit import RateLimiter
from app.settings_store import get_setting
from app.web_auth import require_web_user

router = APIRouter(prefix="/web", tags=["web"])
_login_limit = RateLimiter(max_hits=10, window_sec=600)
_register_limit = RateLimiter(max_hits=5, window_sec=3600)
_code_limit = RateLimiter(max_hits=10, window_sec=600)   # ввод кодов: 2FA, сброс пароля
_mail_limit = RateLimiter(max_hits=5, window_sec=3600)   # «пришлите код» на одну почту / пользователя


def _ip(request: Request) -> str:
    return request.client.host if request.client else "-"


def _limit(limiter: RateLimiter, key: str) -> None:
    if not limiter.allow(key):
        raise DomainError("too_many", 429)


def _log(uid: int, action: str, org_id: int | None, details: dict | None, request: Request) -> None:
    audit.log_action(action, f"org:{org_id}" if org_id else f"user:{uid}", details, ip=_ip(request),
                     actor=f"user:{uid}")


# ---------- Вход, регистрация, пароль ----------

class LoginIn(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=200)


class Login2faIn(BaseModel):
    ticket: str = Field(min_length=10, max_length=300)
    code: str = Field(min_length=4, max_length=20)


class RegisterIn(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=200)
    org_name: str = Field(default="", max_length=120)
    invite: str = Field(default="", max_length=100)
    website: str = ""   # honeypot: скрытое поле, люди его не заполняют


class EmailIn(BaseModel):
    email: EmailStr


class ResetIn(BaseModel):
    email: EmailStr
    code: str = Field(min_length=4, max_length=20)
    password: str = Field(min_length=1, max_length=200)


class CodeIn(BaseModel):
    code: str = Field(min_length=4, max_length=20)


class PasswordIn(BaseModel):
    password: str = Field(min_length=1, max_length=200)


class ChangePasswordIn(BaseModel):
    old: str = Field(min_length=1, max_length=200)
    new: str = Field(min_length=1, max_length=200)


@router.post("/login")
def login(body: LoginIn, request: Request) -> dict:
    _limit(_login_limit, _ip(request))
    return accounts.login(body.email, body.password)


@router.post("/login/2fa")
def login_2fa(body: Login2faIn, request: Request) -> dict:
    _limit(_code_limit, _ip(request))
    return {"token": accounts.login_2fa(body.ticket, body.code)}


@router.post("/register")
def register(body: RegisterIn, request: Request) -> dict:
    if body.website.strip():
        return {"ok": True}
    _limit(_register_limit, _ip(request))
    if body.invite:
        # по приглашению — без своей организации, сразу участник чужой (регистрация может быть закрыта)
        info = members.invite_info(body.invite)
        if info["email"] != body.email.lower():
            raise DomainError("invite_other_email", 403)
        with pool.connection() as conn:
            uid = accounts.create_user(conn, body.email, body.password, verified=True)
        members.accept(body.invite, uid)
        return accounts.login(body.email, body.password)
    if get_setting("registration_open") != "1":
        raise DomainError("registration_closed", 403)
    if len(body.org_name.strip()) < 2:
        raise DomainError("invalid", 422)
    result = accounts.create_account(body.email, body.password, body.org_name)
    try:
        accounts.send_verify_code(result["user_id"])
    except DomainError:
        pass   # почта платформы не настроена — код можно запросить позже из кабинета
    return accounts.login(body.email, body.password)


@router.post("/password/forgot")
def forgot(body: EmailIn, request: Request) -> dict:
    _limit(_mail_limit, _ip(request))
    _limit(_mail_limit, body.email.lower())
    accounts.request_reset(body.email)
    return {"ok": True}   # одинаковый ответ для любой почты


@router.post("/password/reset")
def reset(body: ResetIn, request: Request) -> dict:
    _limit(_code_limit, _ip(request))
    return {"token": accounts.reset_password(body.email, body.code, body.password)}


@router.get("/invites/{token}")
def invite_get(token: str) -> dict:
    return members.invite_info(token)


# ---------- Профиль ----------

@router.get("/me")
def me(user_id: int = Depends(require_web_user)) -> dict:
    return accounts.profile(user_id)


@router.post("/me/verify/send")
def verify_send(request: Request, uid: int = Depends(require_web_user)) -> dict:
    _limit(_mail_limit, f"u{uid}")
    accounts.send_verify_code(uid)
    return {"ok": True}


@router.post("/me/verify")
def verify(body: CodeIn, request: Request, uid: int = Depends(require_web_user)) -> dict:
    _limit(_code_limit, f"u{uid}")
    accounts.confirm_email(uid, body.code)
    return {"ok": True}


@router.post("/me/password")
def change_password(body: ChangePasswordIn, request: Request, uid: int = Depends(require_web_user)) -> dict:
    _limit(_code_limit, f"u{uid}")
    token = accounts.change_password(uid, body.old, body.new)
    _log(uid, "user.password", None, None, request)
    return {"token": token}


@router.post("/me/2fa/send")
def twofa_send(uid: int = Depends(require_web_user)) -> dict:
    _limit(_mail_limit, f"u{uid}")
    accounts.start_2fa(uid)
    return {"ok": True}


@router.post("/me/2fa/enable")
def twofa_enable(body: CodeIn, request: Request, uid: int = Depends(require_web_user)) -> dict:
    _limit(_code_limit, f"u{uid}")
    recovery = accounts.enable_2fa(uid, body.code)
    _log(uid, "user.2fa.enable", None, None, request)
    return {"recovery_codes": recovery}


@router.post("/me/2fa/disable")
def twofa_disable(body: PasswordIn, request: Request, uid: int = Depends(require_web_user)) -> dict:
    _limit(_code_limit, f"u{uid}")
    accounts.disable_2fa(uid, body.password)
    _log(uid, "user.2fa.disable", None, None, request)
    return {"ok": True}


@router.post("/invites/{token}/accept")
def invite_accept(token: str, request: Request, uid: int = Depends(require_web_user)) -> dict:
    org_id = members.accept(token, uid)
    _log(uid, "member.join", org_id, None, request)
    return {"org_id": org_id}


# ---------- Организация: участники ----------

class InviteIn(BaseModel):
    email: EmailStr
    role: str = "developer"


class RoleIn(BaseModel):
    role: str


@router.get("/orgs/{org_id}/members")
def members_list(org_id: int, uid: int = Depends(require_web_user)) -> dict:
    members.require_role(uid, org_id, "viewer")
    return members.list_members(org_id)


@router.post("/orgs/{org_id}/members")
def members_invite(org_id: int, body: InviteIn, request: Request, uid: int = Depends(require_web_user)) -> dict:
    role = members.require_role(uid, org_id, "admin")
    accounts.require_verified(uid)
    _limit(_mail_limit, f"inv{org_id}")
    result = members.invite(org_id, body.email, body.role, uid, role)
    _log(uid, "member.invite", org_id, {"email": body.email, "role": body.role}, request)
    return result


@router.delete("/orgs/{org_id}/invites/{invite_id}")
def invite_revoke(org_id: int, invite_id: int, request: Request, uid: int = Depends(require_web_user)) -> dict:
    members.require_role(uid, org_id, "admin")
    members.revoke_invite(org_id, invite_id)
    _log(uid, "member.invite_revoke", org_id, {"invite_id": invite_id}, request)
    return {"ok": True}


@router.post("/orgs/{org_id}/members/{user_id}/role")
def member_role(org_id: int, user_id: int, body: RoleIn, request: Request,
                uid: int = Depends(require_web_user)) -> dict:
    role = members.require_role(uid, org_id, "admin")
    members.set_role(org_id, user_id, body.role, role)
    _log(uid, "member.role", org_id, {"user_id": user_id, "role": body.role}, request)
    return {"ok": True}


@router.delete("/orgs/{org_id}/members/{user_id}")
def member_remove(org_id: int, user_id: int, request: Request, uid: int = Depends(require_web_user)) -> dict:
    role = members.require_role(uid, org_id, "viewer")
    members.remove(org_id, user_id, uid, role)
    _log(uid, "member.remove", org_id, {"user_id": user_id}, request)
    return {"ok": True}


# ---------- Домены ----------

class DomainIn(BaseModel):
    domain: str = Field(min_length=4, max_length=253)


class TestSendIn(BaseModel):
    domain_id: int
    to: EmailStr
    stream: str = "transactional"


def _own_domain(domain_id: int, org_id: int) -> dict:
    return domains.get_domain(domain_id, org_id)   # not_found для чужого домена


@router.get("/orgs/{org_id}/domains")
def domain_list(org_id: int, uid: int = Depends(require_web_user)) -> list[dict]:
    members.require_role(uid, org_id, "viewer")
    return domains.list_domains(org_id)


@router.post("/orgs/{org_id}/domains")
def domain_create(org_id: int, body: DomainIn, request: Request, uid: int = Depends(require_web_user)) -> dict:
    members.require_role(uid, org_id, "developer")
    accounts.require_verified(uid)
    result = domains.create_domain(org_id, body.domain)
    _log(uid, "domain.create", org_id, {"domain": result["domain"]}, request)
    return result


@router.get("/orgs/{org_id}/domains/{domain_id}")
def domain_get(org_id: int, domain_id: int, uid: int = Depends(require_web_user)) -> dict:
    members.require_role(uid, org_id, "viewer")
    return _own_domain(domain_id, org_id)


@router.post("/orgs/{org_id}/domains/{domain_id}/check")
def domain_check(org_id: int, domain_id: int, uid: int = Depends(require_web_user)) -> dict:
    members.require_role(uid, org_id, "developer")
    _own_domain(domain_id, org_id)
    return domains.check_dns(domain_id)


@router.delete("/orgs/{org_id}/domains/{domain_id}")
def domain_delete(org_id: int, domain_id: int, request: Request, uid: int = Depends(require_web_user)) -> dict:
    members.require_role(uid, org_id, "admin")
    domains.delete_domain(domain_id, org_id)
    _log(uid, "domain.delete", org_id, {"domain_id": domain_id}, request)
    return {"ok": True}


@router.post("/orgs/{org_id}/test-send")
def test_send(org_id: int, body: TestSendIn, request: Request, uid: int = Depends(require_web_user)) -> dict:
    members.require_role(uid, org_id, "developer")
    _limit(_mail_limit, f"test{org_id}")
    d = _own_domain(body.domain_id, org_id)
    auth = {"org_id": org_id, "stream": body.stream, "allowed_domains": []}
    payload = {
        "stream": body.stream, "from": {"email": f"no-reply@{d['domain']}", "name": d["org_name"]},
        "to": [{"email": body.to, "name": ""}], "subject": "Проверка отправки — Почтарь",
        "text": f"Тестовое письмо с домена {d['domain']}. Если вы его видите — всё настроено.",
        "html": f"<p>Тестовое письмо с домена <b>{d['domain']}</b>.</p><p>Если вы его видите — всё настроено.</p>",
        "tags": ["test"], "metadata": {"source": "cabinet"},
    }
    result = sending.send_message(auth, payload, source="test")
    _log(uid, "message.test_send", org_id, {"to": body.to, "domain_id": body.domain_id}, request)
    return result[0]


# ---------- Доступы: SMTP и API-ключи (viewer не видит) ----------

class AccessIn(BaseModel):
    kind: str = Field(pattern="^(smtp|api)$")
    name: str = Field(default="", max_length=120)
    stream: str = "transactional"
    allowed_domains: list[str] = Field(default_factory=list, max_length=50)


class FlagIn(BaseModel):
    value: bool


@router.get("/orgs/{org_id}/access")
def access_list(org_id: int, uid: int = Depends(require_web_user)) -> dict:
    members.require_role(uid, org_id, "developer")
    return {"smtp": credentials.list_smtp(org_id), "api": credentials.list_api_keys(org_id)}


@router.post("/orgs/{org_id}/access")
def access_create(org_id: int, body: AccessIn, request: Request, uid: int = Depends(require_web_user)) -> dict:
    members.require_role(uid, org_id, "developer")
    accounts.require_verified(uid)
    if body.kind == "smtp":
        result = credentials.create_smtp(org_id, body.name, body.stream, body.allowed_domains)
    else:
        result = credentials.create_api_key(org_id, body.name, body.stream, [], body.allowed_domains)
    _log(uid, f"access.{body.kind}.create", org_id, {"id": result["id"], "stream": body.stream}, request)
    return result


@router.post("/orgs/{org_id}/access/smtp/{cred_id}/disabled")
def smtp_disable(org_id: int, cred_id: int, body: FlagIn, request: Request,
                 uid: int = Depends(require_web_user)) -> dict:
    members.require_role(uid, org_id, "developer")
    credentials.set_smtp_disabled(cred_id, body.value, org_id)
    _log(uid, "access.smtp.disable" if body.value else "access.smtp.enable", org_id, {"id": cred_id}, request)
    return {"ok": True}


@router.post("/orgs/{org_id}/access/api/{key_id}/revoke")
def api_key_revoke(org_id: int, key_id: int, request: Request, uid: int = Depends(require_web_user)) -> dict:
    members.require_role(uid, org_id, "developer")
    credentials.revoke_api_key(key_id, org_id)
    _log(uid, "access.api.revoke", org_id, {"id": key_id}, request)
    return {"ok": True}


# ---------- Журнал писем и аналитика ----------

@router.get("/orgs/{org_id}/messages")
def message_list(org_id: int, q: str = "", status: str = "", before_id: int | None = None,
                 uid: int = Depends(require_web_user)) -> list[dict]:
    members.require_role(uid, org_id, "viewer")
    return sending.list_messages(org_id, q[:200], status[:20], 100, before_id)


@router.get("/orgs/{org_id}/messages/{public_id}")
def message_get(org_id: int, public_id: str, uid: int = Depends(require_web_user)) -> dict:
    members.require_role(uid, org_id, "viewer")
    return sending.get_message(public_id, org_id)


@router.get("/orgs/{org_id}/stats")
def stats_get(org_id: int, days: int = 14, stream: str = "", uid: int = Depends(require_web_user)) -> dict:
    members.require_role(uid, org_id, "viewer")
    return stats.series(org_id, days, stream[:20])


# ---------- Подавления ----------

class SuppressionIn(BaseModel):
    email: str = Field(min_length=3, max_length=320)
    scope: str = Field(default="all", pattern="^(all|bulk)$")


class SuppressionImportIn(BaseModel):
    content: str = Field(max_length=20_000_000)
    scope: str = Field(default="all", pattern="^(all|bulk)$")


@router.get("/orgs/{org_id}/suppressions")
def suppression_list(org_id: int, q: str = "", reason: str = "", before_id: int | None = None,
                     uid: int = Depends(require_web_user)) -> list[dict]:
    members.require_role(uid, org_id, "viewer")
    return suppressions.list_suppressions(org_id, q[:200], reason[:20], 100, before_id)


@router.post("/orgs/{org_id}/suppressions")
def suppression_add(org_id: int, body: SuppressionIn, request: Request, uid: int = Depends(require_web_user)) -> dict:
    members.require_role(uid, org_id, "developer")
    result = suppressions.add_manual(org_id, body.email, body.scope)
    _log(uid, "suppression.add", org_id, {"email": result["email"]}, request)
    return result


@router.post("/orgs/{org_id}/suppressions/import")
def suppression_import(org_id: int, body: SuppressionImportIn, request: Request,
                       uid: int = Depends(require_web_user)) -> dict:
    members.require_role(uid, org_id, "developer")
    result = suppressions.import_csv(org_id, body.content, body.scope)
    _log(uid, "suppression.import", org_id, result, request)
    return result


@router.get("/orgs/{org_id}/suppressions/export")
def suppression_export(org_id: int, uid: int = Depends(require_web_user)) -> Response:
    members.require_role(uid, org_id, "viewer")
    return Response(suppressions.export_csv(org_id), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="suppressions-{org_id}.csv"'})


@router.delete("/orgs/{org_id}/suppressions/{suppression_id}")
def suppression_delete(org_id: int, suppression_id: int, request: Request,
                       uid: int = Depends(require_web_user)) -> dict:
    members.require_role(uid, org_id, "developer")
    suppressions.remove(org_id, suppression_id)
    _log(uid, "suppression.delete", org_id, {"id": suppression_id}, request)
    return {"ok": True}


# ---------- Вебхуки (viewer не видит) ----------

class WebhookIn(BaseModel):
    url: str = Field(min_length=8, max_length=2000)
    events: list[str] = Field(default_factory=lambda: list(webhooks.DEFAULT_EVENTS), max_length=10)


class WebhookPatch(BaseModel):
    url: str | None = Field(default=None, max_length=2000)
    events: list[str] | None = Field(default=None, max_length=10)
    enabled: bool | None = None


@router.get("/orgs/{org_id}/webhooks")
def webhook_list(org_id: int, uid: int = Depends(require_web_user)) -> list[dict]:
    members.require_role(uid, org_id, "developer")
    return webhooks.list_webhooks(org_id)


@router.post("/orgs/{org_id}/webhooks")
def webhook_create(org_id: int, body: WebhookIn, request: Request, uid: int = Depends(require_web_user)) -> dict:
    members.require_role(uid, org_id, "developer")
    result = webhooks.create(org_id, body.url, body.events)
    _log(uid, "webhook.create", org_id, {"id": result["id"], "url": body.url}, request)
    return result


@router.patch("/orgs/{org_id}/webhooks/{webhook_id}")
def webhook_update(org_id: int, webhook_id: int, body: WebhookPatch, request: Request,
                   uid: int = Depends(require_web_user)) -> dict:
    members.require_role(uid, org_id, "developer")
    webhooks.update(webhook_id, org_id, url=body.url, events=body.events, enabled=body.enabled)
    _log(uid, "webhook.update", org_id, {"id": webhook_id, **body.model_dump(exclude_none=True)}, request)
    return {"ok": True}


@router.delete("/orgs/{org_id}/webhooks/{webhook_id}")
def webhook_delete(org_id: int, webhook_id: int, request: Request, uid: int = Depends(require_web_user)) -> dict:
    members.require_role(uid, org_id, "developer")
    webhooks.delete(webhook_id, org_id)
    _log(uid, "webhook.delete", org_id, {"id": webhook_id}, request)
    return {"ok": True}


@router.post("/orgs/{org_id}/webhooks/{webhook_id}/test")
def webhook_test(org_id: int, webhook_id: int, uid: int = Depends(require_web_user)) -> dict:
    members.require_role(uid, org_id, "developer")
    return webhooks.send_test(webhook_id, org_id)


@router.post("/orgs/{org_id}/webhooks/{webhook_id}/secret")
def webhook_secret(org_id: int, webhook_id: int, request: Request, uid: int = Depends(require_web_user)) -> dict:
    members.require_role(uid, org_id, "developer")
    _log(uid, "webhook.reveal_secret", org_id, {"id": webhook_id}, request)
    return {"secret": webhooks.reveal_secret(webhook_id, org_id)}


# ---------- Баланс и оплата ----------

class TopupIn(BaseModel):
    amount: float = Field(gt=0, le=1_000_000)


@router.get("/orgs/{org_id}/billing")
def billing_get(org_id: int, uid: int = Depends(require_web_user)) -> dict:
    members.require_role(uid, org_id, "viewer")
    return billing.billing_info(org_id)


@router.post("/orgs/{org_id}/billing/topup")
def billing_topup(org_id: int, body: TopupIn, request: Request, uid: int = Depends(require_web_user)) -> dict:
    members.require_role(uid, org_id, "admin")
    with pool.connection() as conn:
        email = conn.execute("SELECT email FROM users WHERE id = %s", (uid,)).fetchone()["email"]
    res = billing.create_payment(org_id, uid, body.amount, email)
    _log(uid, "billing.topup", org_id, {"amount": body.amount}, request)
    return res


@router.post("/orgs/{org_id}/billing/payments/{payment_id}/check")
def billing_check(org_id: int, payment_id: int, uid: int = Depends(require_web_user)) -> dict:
    members.require_role(uid, org_id, "viewer")
    return billing.check_payment_of_org(org_id, payment_id)


# ---------- Проверка рассылок ----------

class PreflightIn(BaseModel):
    subject: str = Field(default="", max_length=998)
    html: str = Field(default="", max_length=5_000_000)
    text: str = Field(default="", max_length=5_000_000)


@router.get("/orgs/{org_id}/preflight")
def preflight_list(org_id: int, uid: int = Depends(require_web_user)) -> list[dict]:
    members.require_role(uid, org_id, "viewer")
    return preflight.recent(org_id)


@router.post("/orgs/{org_id}/preflight")
def preflight_test(org_id: int, body: PreflightIn, uid: int = Depends(require_web_user)) -> dict:
    members.require_role(uid, org_id, "developer")
    return preflight.analyze(subject=body.subject, html=body.html, text=body.text)


# ---------- Шаблоны писем и лучшее время ----------

class TemplateIn(BaseModel):
    slug: str = Field(max_length=64)
    name: str = Field(max_length=120)
    subject: str = Field(default="", max_length=998)
    html: str = Field(default="", max_length=2_000_000)
    text: str = Field(default="", max_length=2_000_000)
    sample: dict = Field(default_factory=dict)
    note: str = Field(default="", max_length=300)


class TemplatePreviewIn(BaseModel):
    subject: str = Field(default="", max_length=998)
    html: str = Field(default="", max_length=2_000_000)
    text: str = Field(default="", max_length=2_000_000)
    variables: dict = Field(default_factory=dict)


class TemplateVersionIn(BaseModel):
    version: int = Field(ge=1)


@router.get("/orgs/{org_id}/templates")
def templates_list(org_id: int, uid: int = Depends(require_web_user)) -> list[dict]:
    members.require_role(uid, org_id, "viewer")
    return templates.list_templates(org_id)


@router.post("/orgs/{org_id}/templates/preview")
def template_preview(org_id: int, body: TemplatePreviewIn, uid: int = Depends(require_web_user)) -> dict:
    members.require_role(uid, org_id, "viewer")
    out = templates.render(body.subject, body.html, body.text, body.variables)
    out["variables"] = templates.variables_of(body.subject, body.html, body.text)
    return out


@router.post("/orgs/{org_id}/templates")
def template_create(org_id: int, body: TemplateIn, request: Request, uid: int = Depends(require_web_user)) -> dict:
    members.require_role(uid, org_id, "developer")
    out = templates.save_template(org_id, None, body.model_dump())
    _log(uid, "template.create", org_id, {"id": out["id"], "slug": body.slug}, request)
    return out


@router.get("/orgs/{org_id}/templates/{template_id}")
def template_get(org_id: int, template_id: int, version: int | None = None,
                 uid: int = Depends(require_web_user)) -> dict:
    members.require_role(uid, org_id, "viewer")
    return templates.get_template(template_id, org_id, version)


@router.post("/orgs/{org_id}/templates/{template_id}")
def template_save(org_id: int, template_id: int, body: TemplateIn, request: Request,
                  uid: int = Depends(require_web_user)) -> dict:
    members.require_role(uid, org_id, "developer")
    out = templates.save_template(org_id, template_id, body.model_dump())
    _log(uid, "template.save", org_id, {"id": template_id, "version": out["version"]}, request)
    return out


@router.post("/orgs/{org_id}/templates/{template_id}/current")
def template_current(org_id: int, template_id: int, body: TemplateVersionIn, request: Request,
                     uid: int = Depends(require_web_user)) -> dict:
    members.require_role(uid, org_id, "developer")
    out = templates.set_version(template_id, org_id, body.version)
    _log(uid, "template.version", org_id, {"id": template_id, "version": body.version}, request)
    return out


@router.delete("/orgs/{org_id}/templates/{template_id}")
def template_delete(org_id: int, template_id: int, request: Request, uid: int = Depends(require_web_user)) -> dict:
    members.require_role(uid, org_id, "developer")
    templates.delete_template(template_id, org_id)
    _log(uid, "template.delete", org_id, {"id": template_id}, request)
    return {"ok": True}


@router.get("/orgs/{org_id}/best-hours")
def best_hours(org_id: int, uid: int = Depends(require_web_user)) -> list[dict]:
    members.require_role(uid, org_id, "viewer")
    return scheduling.best_hours(org_id)
