"""Админка владельца платформы: /api/admin/*"""
from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, EmailStr, Field

from app import accounts, audit, billing, clients as clients_mod, credentials, domains, preflight, reputation, routing, scheduling, sending, servers, smart, stats, suppressions, system_mail, templates, webhooks
from app.alerts import raise_alert
from app.auth import login as admin_login, login_2fa as admin_login_2fa, require_admin
from app.db import pool
from app.errors import DomainError
from app.jobs import queue_stats
from app.notify import send_to_admins
from app.settings_store import get_setting, set_settings
from app.token_crypto import encrypt_secret

router = APIRouter()
protected = APIRouter(dependencies=[Depends(require_admin)])


def _ip(request: Request) -> str:
    return request.client.host if request.client else ""


class LoginIn(BaseModel):
    password: str = Field(min_length=1, max_length=200)


class PasswordIn(BaseModel):
    password: str = Field(min_length=1, max_length=200)


class ClientIn(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=200)
    org_name: str = Field(min_length=2, max_length=120)
    trust: str | None = None   # start | trusted; None — как в настройке new_client_trust
    trust_mode: str = "auto"   # auto — уровень меняет рейтинг; manual — закреплён


class ClientUpdateIn(BaseModel):
    name: str | None = Field(default=None, max_length=120)
    status: str | None = None
    paused_reason: str = Field(default="", max_length=300)
    daily_limit: int | None = Field(default=None, ge=0, le=10_000_000)
    trust: str | None = None        # start | trusted — перевод между уровнями
    trust_mode: str | None = None   # auto | manual
    tariff_id: int | None = None
    note: str | None = Field(default=None, max_length=1000)
    own_fallback: str | None = None   # личный сервер недоступен: wait | shared
    set_tariff: bool = False   # tariff_id=None означает «снять тариф» только при set_tariff


class BalanceIn(BaseModel):
    amount: float = Field(ge=-10_000_000, le=10_000_000)
    note: str = Field(default="", max_length=300)


class TariffIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    price_per_1000: float = Field(ge=0, le=1_000_000)
    daily_limit: int = Field(default=0, ge=0, le=10_000_000)
    description: str = Field(default="", max_length=500)
    active: bool = True


class PreflightIn(BaseModel):
    subject: str = Field(default="", max_length=998)
    html: str = Field(default="", max_length=5_000_000)
    text: str = Field(default="", max_length=5_000_000)


class OrgStatusIn(BaseModel):
    status: str
    reason: str = Field(default="", max_length=500)


class Login2faIn(BaseModel):
    ticket: str = Field(min_length=10, max_length=300)
    code: str = Field(min_length=4, max_length=20)


@router.post("/login")
def login(body: LoginIn, request: Request) -> dict:
    return admin_login(body.password, _ip(request))


@router.post("/login/2fa")
def login_2fa(body: Login2faIn, request: Request) -> dict:
    token = admin_login_2fa(body.ticket, body.code, _ip(request))
    audit.log_action("admin.login_2fa", ip=_ip(request))
    return {"token": token}


@protected.get("/overview")
def overview() -> dict:
    with pool.connection() as conn:
        counts = conn.execute(
            """SELECT (SELECT COUNT(*) FROM organizations)::int AS organizations,
                      (SELECT COUNT(*) FROM users)::int AS users,
                      (SELECT COUNT(*) FROM alerts WHERE resolved_at IS NULL)::int AS open_alerts"""
        ).fetchone()
        alerts = conn.execute(
            "SELECT id, level, kind, text, sent_at, created_at FROM alerts "
            "WHERE resolved_at IS NULL ORDER BY id DESC LIMIT 20").fetchall()
    return {**counts, "alerts": alerts, "queues": queue_stats()}


@protected.get("/clients")
def clients() -> list[dict]:
    return clients_mod.list_clients()


@protected.post("/clients")
def create_client(body: ClientIn, request: Request) -> dict:
    result = accounts.create_account(body.email, body.password, body.org_name, status="active",
                                     trust=body.trust, trust_mode=body.trust_mode)
    audit.log_action("client.create", f"org:{result['org_id']}",
                     {"email": body.email, "trust": result["trust"], "trust_mode": body.trust_mode}, ip=_ip(request))
    return result


@protected.post("/clients/{org_id}")
def client_update(org_id: int, body: ClientUpdateIn, request: Request) -> dict:
    data = body.model_dump(exclude_none=True, exclude={"set_tariff"})
    if body.set_tariff:
        data["tariff_id"] = body.tariff_id
    if "status" not in data:
        data.pop("paused_reason", None)
    clients_mod.update_client(org_id, data)
    audit.log_action("client.update", f"org:{org_id}", data, ip=_ip(request))
    return {"ok": True}


@protected.post("/clients/{org_id}/password")
def client_password(org_id: int, body: PasswordIn, request: Request) -> dict:
    email = accounts.admin_set_owner_password(org_id, body.password)
    audit.log_action("client.password", f"org:{org_id}", ip=_ip(request))
    return {"ok": True, "email": email}


@protected.get("/clients/{org_id}/billing")
def client_billing(org_id: int) -> dict:
    return billing.billing_info(org_id)


@protected.post("/clients/{org_id}/balance")
def client_balance(org_id: int, body: BalanceIn, request: Request) -> dict:
    row = billing.adjust_balance(org_id, body.amount, body.note)
    audit.log_action("client.balance", f"org:{org_id}", body.model_dump(), ip=_ip(request))
    return {"ok": True, "balance": row["balance"]}


@protected.post("/clients/score")
def clients_score(request: Request) -> dict:
    paused = clients_mod.score_all()
    audit.log_action("clients.score", "clients", {"paused": paused}, ip=_ip(request))
    return {"paused": paused}


# ---------- Тарифы ----------

@protected.get("/tariffs")
def tariffs() -> list[dict]:
    return billing.list_tariffs()


@protected.post("/tariffs")
def tariff_create(body: TariffIn, request: Request) -> dict:
    row = billing.save_tariff(None, body.model_dump())
    audit.log_action("tariff.create", f"tariff:{row['id']}", body.model_dump(), ip=_ip(request))
    return row


@protected.post("/tariffs/{tariff_id}")
def tariff_update(tariff_id: int, body: TariffIn, request: Request) -> dict:
    row = billing.save_tariff(tariff_id, body.model_dump())
    audit.log_action("tariff.update", f"tariff:{tariff_id}", body.model_dump(), ip=_ip(request))
    return row


@protected.delete("/tariffs/{tariff_id}")
def tariff_delete(tariff_id: int, request: Request) -> dict:
    billing.delete_tariff(tariff_id)
    audit.log_action("tariff.delete", f"tariff:{tariff_id}", {}, ip=_ip(request))
    return {"ok": True}


# ---------- Проверка рассылок (preflight) ----------

@protected.get("/preflight")
def preflight_list(org_id: int | None = None) -> list[dict]:
    return preflight.recent(org_id)


@protected.post("/preflight/test")
def preflight_test(body: PreflightIn) -> dict:
    return preflight.analyze(subject=body.subject, html=body.html, text=body.text)


# ---------- Шаблоны писем ----------

class TemplateIn(BaseModel):
    org_id: int | None = None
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


@protected.get("/templates")
def templates_list(org_id: int | None = None) -> list[dict]:
    return templates.list_templates(org_id)


@protected.post("/templates/preview")
def template_preview(body: TemplatePreviewIn) -> dict:
    out = templates.render(body.subject, body.html, body.text, body.variables)
    out["variables"] = templates.variables_of(body.subject, body.html, body.text)
    return out


@protected.post("/templates")
def template_create(body: TemplateIn, request: Request) -> dict:
    if not body.org_id:
        raise DomainError("invalid", 422)
    out = templates.save_template(body.org_id, None, body.model_dump())
    audit.log_action("template.create", f"org:{body.org_id}", {"id": out["id"], "slug": body.slug}, ip=_ip(request))
    return out


@protected.get("/templates/{template_id}")
def template_get(template_id: int, version: int | None = None) -> dict:
    return templates.get_template(template_id, None, version)


@protected.post("/templates/{template_id}")
def template_save(template_id: int, body: TemplateIn, request: Request) -> dict:
    org_id = templates.get_template(template_id)["org_id"]
    out = templates.save_template(org_id, template_id, body.model_dump())
    audit.log_action("template.save", f"template:{template_id}", {"version": out["version"]}, ip=_ip(request))
    return out


@protected.post("/templates/{template_id}/current")
def template_current(template_id: int, body: TemplateVersionIn, request: Request) -> dict:
    out = templates.set_version(template_id, None, body.version)
    audit.log_action("template.version", f"template:{template_id}", body.model_dump(), ip=_ip(request))
    return out


@protected.delete("/templates/{template_id}")
def template_delete(template_id: int, request: Request) -> dict:
    templates.delete_template(template_id, None)
    audit.log_action("template.delete", f"template:{template_id}", {}, ip=_ip(request))
    return {"ok": True}


@protected.get("/best-hours")
def best_hours(org_id: int) -> list[dict]:
    return scheduling.best_hours(org_id)


@protected.post("/clients/{org_id}/status")
def client_status(org_id: int, body: OrgStatusIn, request: Request) -> dict:
    accounts.set_org_status(org_id, body.status, body.reason)
    audit.log_action("client.status", f"org:{org_id}", body.model_dump(), ip=_ip(request))
    return {"ok": True}


@protected.get("/audit")
def audit_log() -> list[dict]:
    return audit.recent()


@protected.post("/telegram/test")
def telegram_test(request: Request) -> dict:
    audit.log_action("telegram.test", ip=_ip(request))
    return {"ok": send_to_admins("✅ Тест оповещений Почтаря")}


@protected.post("/alerts/test")
def alert_test() -> dict:
    """Проверка всей цепочки: таблица alerts → воркер → Telegram."""
    return {"id": raise_alert("test", "Проверочная тревога из админки", level="info")}


# ---------- Этап 1: домены, доступы, журнал писем, серверы и IP ----------

class DomainIn(BaseModel):
    org_id: int
    domain: str = Field(min_length=4, max_length=253)


class FlagIn(BaseModel):
    value: bool


class AccessIn(BaseModel):
    org_id: int
    kind: str = Field(pattern="^(smtp|api)$")
    name: str = Field(default="", max_length=120)
    stream: str = "transactional"
    allowed_domains: list[str] = Field(default_factory=list, max_length=50)


class NodeIn(BaseModel):
    name: str = Field(pattern=r"^[a-z0-9-]{1,40}$")
    api_url: str = Field(min_length=8, max_length=300)


class IpIn(BaseModel):
    ip: str = Field(min_length=3, max_length=64)
    node_id: int | None = None
    pool: str = "transactional"
    ptr_name: str = Field(default="", max_length=253)
    status: str = Field(default="warmup", pattern="^(warmup|active|paused|retired)$")
    weight: int = Field(default=100, ge=1, le=1000)


class TestSendIn(BaseModel):
    domain_id: int
    to: EmailStr
    stream: str = "transactional"


@protected.get("/domains")
def domain_list(org_id: int | None = None) -> list[dict]:
    return domains.list_domains(org_id)


@protected.post("/domains")
def domain_create(body: DomainIn, request: Request) -> dict:
    result = domains.create_domain(body.org_id, body.domain)
    audit.log_action("domain.create", f"domain:{result['id']}", {"domain": result["domain"], "org_id": body.org_id},
                     ip=_ip(request))
    return result


@protected.get("/domains/{domain_id}")
def domain_get(domain_id: int) -> dict:
    return domains.get_domain(domain_id)


@protected.post("/domains/{domain_id}/check")
def domain_check(domain_id: int) -> dict:
    return domains.check_dns(domain_id)


@protected.post("/domains/{domain_id}/manual")
def domain_manual(domain_id: int, body: FlagIn, request: Request) -> dict:
    result = domains.set_manual_verified(domain_id, body.value)
    audit.log_action("domain.manual_verify", f"domain:{domain_id}", {"value": body.value}, ip=_ip(request))
    return result


@protected.delete("/domains/{domain_id}")
def domain_delete(domain_id: int, request: Request) -> dict:
    domains.delete_domain(domain_id)
    audit.log_action("domain.delete", f"domain:{domain_id}", ip=_ip(request))
    return {"ok": True}


@protected.get("/access")
def access_list(org_id: int | None = None) -> dict:
    return {"smtp": credentials.list_smtp(org_id), "api": credentials.list_api_keys(org_id)}


@protected.post("/access")
def access_create(body: AccessIn, request: Request) -> dict:
    if body.kind == "smtp":
        result = credentials.create_smtp(body.org_id, body.name, body.stream, body.allowed_domains)
    else:
        result = credentials.create_api_key(body.org_id, body.name, body.stream, [], body.allowed_domains)
    audit.log_action(f"access.{body.kind}.create", f"org:{body.org_id}",
                     {"id": result["id"], "stream": body.stream, "name": body.name}, ip=_ip(request))
    return result


@protected.post("/access/smtp/{cred_id}/disabled")
def smtp_disable(cred_id: int, body: FlagIn, request: Request) -> dict:
    credentials.set_smtp_disabled(cred_id, body.value)
    audit.log_action("access.smtp.disable" if body.value else "access.smtp.enable", f"smtp:{cred_id}", ip=_ip(request))
    return {"ok": True}


@protected.post("/access/api/{key_id}/revoke")
def api_key_revoke(key_id: int, request: Request) -> dict:
    credentials.revoke_api_key(key_id)
    audit.log_action("access.api.revoke", f"api_key:{key_id}", ip=_ip(request))
    return {"ok": True}


@protected.get("/messages")
def message_list(org_id: int | None = None, q: str = "", status: str = "", before_id: int | None = None) -> list[dict]:
    return sending.list_messages(org_id, q[:200], status[:20], 100, before_id)


@protected.get("/messages/{public_id}")
def message_get(public_id: str) -> dict:
    return sending.get_message(public_id)


@protected.post("/test-send")
def test_send(body: TestSendIn, request: Request) -> dict:
    """Тестовое письмо от no-reply@<домен> — проверка всей цепочки: журнал → KumoMTA → событие."""
    d = domains.get_domain(body.domain_id)
    auth = {"org_id": d["org_id"], "stream": body.stream, "allowed_domains": []}
    payload = {
        "stream": body.stream, "from": {"email": f"no-reply@{d['domain']}", "name": d["org_name"]},
        "to": [{"email": body.to, "name": ""}], "subject": "Проверка отправки — Почтарь",
        "text": f"Тестовое письмо с домена {d['domain']}. Если вы его видите — цепочка работает.",
        "html": f"<p>Тестовое письмо с домена <b>{d['domain']}</b>.</p><p>Если вы его видите — цепочка работает.</p>",
        "tags": ["test"], "metadata": {"source": "admin"},
    }
    result = sending.send_message(auth, payload, source="test")
    audit.log_action("message.test_send", f"domain:{body.domain_id}", {"to": body.to}, ip=_ip(request))
    return result[0]


@protected.get("/infra")
def infra() -> dict:
    with pool.connection() as conn:
        nodes = conn.execute("SELECT id, name, api_url, enabled, version, last_seen_at, created_at FROM mta_nodes "
                             "ORDER BY id").fetchall()
        pools = conn.execute("SELECT id, name, description FROM ip_pools ORDER BY id").fetchall()
        ips = conn.execute(
            """SELECT a.id, a.ip, a.ptr_name, a.weight, a.status, a.warmup_started_at, a.ptr_ok, a.ptr_checked_at,
                      n.name AS node, p.name AS pool
               FROM ip_addresses a LEFT JOIN mta_nodes n ON n.id = a.node_id LEFT JOIN ip_pools p ON p.id = a.pool_id
               ORDER BY a.id""").fetchall()
        limits = conn.execute("SELECT ip_id, provider, max_per_hour FROM warmup_limits ORDER BY ip_id NULLS FIRST, "
                              "provider").fetchall()
    return {"nodes": nodes, "pools": pools, "ips": ips, "limits": limits, "external": routing.list_external(),
            "providers": ["default", *routing.PROVIDERS]}


@protected.post("/infra/nodes")
def node_create(body: NodeIn, request: Request) -> dict:
    with pool.connection() as conn:
        row = conn.execute(
            """INSERT INTO mta_nodes (name, api_url) VALUES (%s, %s)
               ON CONFLICT (name) DO UPDATE SET api_url = EXCLUDED.api_url RETURNING id""",
            (body.name, body.api_url.rstrip("/")),
        ).fetchone()
    audit.log_action("infra.node.save", f"node:{body.name}", {"api_url": body.api_url}, ip=_ip(request))
    return {"id": row["id"]}


@protected.post("/infra/nodes/{node_id}/enabled")
def node_enabled(node_id: int, body: FlagIn, request: Request) -> dict:
    with pool.connection() as conn:
        if conn.execute("UPDATE mta_nodes SET enabled = %s WHERE id = %s", (body.value, node_id)).rowcount == 0:
            raise DomainError("not_found", 404)
    audit.log_action("infra.node.enabled", f"node:{node_id}", {"value": body.value}, ip=_ip(request))
    return {"ok": True}


@protected.post("/infra/ips")
def ip_save(body: IpIn, request: Request) -> dict:
    with pool.connection() as conn:
        pool_row = conn.execute("SELECT id FROM ip_pools WHERE name = %s", (body.pool,)).fetchone()
        if pool_row is None:
            raise DomainError("invalid", 422)
        row = conn.execute(
            """INSERT INTO ip_addresses (ip, node_id, pool_id, ptr_name, status, weight, warmup_started_at)
               VALUES (%s, %s, %s, %s, %s, %s, CASE WHEN %s = 'warmup' THEN CURRENT_DATE END)
               ON CONFLICT (ip) DO UPDATE SET node_id = EXCLUDED.node_id, pool_id = EXCLUDED.pool_id,
                   ptr_name = EXCLUDED.ptr_name, status = EXCLUDED.status, weight = EXCLUDED.weight,
                   warmup_started_at = COALESCE(ip_addresses.warmup_started_at, EXCLUDED.warmup_started_at)
               RETURNING id""",
            (body.ip.strip(), body.node_id, pool_row["id"], body.ptr_name.strip().lower(), body.status, body.weight,
             body.status),
        ).fetchone()
    audit.log_action("infra.ip.save", f"ip:{body.ip}", body.model_dump(), ip=_ip(request))
    return {"id": row["id"]}


# ---------- Этап 2: статистика, подавления, вебхуки ----------

class SuppressionIn(BaseModel):
    org_id: int
    email: str = Field(min_length=3, max_length=320)
    scope: str = Field(default="all", pattern="^(all|bulk)$")


class SuppressionImportIn(BaseModel):
    org_id: int
    content: str = Field(max_length=20_000_000)
    scope: str = Field(default="all", pattern="^(all|bulk)$")


class WebhookIn(BaseModel):
    org_id: int
    url: str = Field(min_length=8, max_length=2000)
    events: list[str] = Field(default_factory=lambda: list(webhooks.DEFAULT_EVENTS), max_length=10)


class WebhookPatch(BaseModel):
    url: str | None = Field(default=None, max_length=2000)
    events: list[str] | None = Field(default=None, max_length=10)
    enabled: bool | None = None


@protected.get("/stats")
def stats_get(org_id: int | None = None, days: int = 14, stream: str = "") -> dict:
    return stats.series(org_id, days, stream[:20])


@protected.get("/suppressions")
def suppression_list(org_id: int | None = None, q: str = "", reason: str = "",
                     before_id: int | None = None) -> list[dict]:
    return suppressions.list_suppressions(org_id, q[:200], reason[:20], 100, before_id)


@protected.post("/suppressions")
def suppression_add(body: SuppressionIn, request: Request) -> dict:
    result = suppressions.add_manual(body.org_id, body.email, body.scope)
    audit.log_action("suppression.add", f"org:{body.org_id}", {"email": result["email"], "scope": body.scope},
                     ip=_ip(request))
    return result


@protected.post("/suppressions/import")
def suppression_import(body: SuppressionImportIn, request: Request) -> dict:
    result = suppressions.import_csv(body.org_id, body.content, body.scope)
    audit.log_action("suppression.import", f"org:{body.org_id}", {**result, "scope": body.scope}, ip=_ip(request))
    return result


@protected.get("/suppressions/export")
def suppression_export(org_id: int) -> Response:
    return Response(suppressions.export_csv(org_id), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="suppressions-{org_id}.csv"'})


@protected.delete("/suppressions/{suppression_id}")
def suppression_delete(suppression_id: int, request: Request) -> dict:
    suppressions.remove(None, suppression_id)
    audit.log_action("suppression.delete", f"suppression:{suppression_id}", ip=_ip(request))
    return {"ok": True}


@protected.get("/webhooks")
def webhook_list(org_id: int | None = None) -> list[dict]:
    return webhooks.list_webhooks(org_id)


@protected.post("/webhooks")
def webhook_create(body: WebhookIn, request: Request) -> dict:
    result = webhooks.create(body.org_id, body.url, body.events)
    audit.log_action("webhook.create", f"webhook:{result['id']}", {"url": body.url, "org_id": body.org_id},
                     ip=_ip(request))
    return result


@protected.patch("/webhooks/{webhook_id}")
def webhook_update(webhook_id: int, body: WebhookPatch, request: Request) -> dict:
    webhooks.update(webhook_id, None, url=body.url, events=body.events, enabled=body.enabled)
    audit.log_action("webhook.update", f"webhook:{webhook_id}", body.model_dump(exclude_none=True), ip=_ip(request))
    return {"ok": True}


@protected.delete("/webhooks/{webhook_id}")
def webhook_delete(webhook_id: int, request: Request) -> dict:
    webhooks.delete(webhook_id, None)
    audit.log_action("webhook.delete", f"webhook:{webhook_id}", ip=_ip(request))
    return {"ok": True}


@protected.post("/webhooks/{webhook_id}/test")
def webhook_test(webhook_id: int) -> dict:
    return webhooks.send_test(webhook_id, None)


@protected.post("/webhooks/{webhook_id}/secret")
def webhook_secret(webhook_id: int, request: Request) -> dict:
    audit.log_action("webhook.reveal_secret", f"webhook:{webhook_id}", ip=_ip(request))
    return {"secret": webhooks.reveal_secret(webhook_id, None)}


# ---------- Этап 4: выходы, маршруты, прогрев, очереди ----------

class LimitIn(BaseModel):
    daily_limit: int = Field(ge=0, le=10_000_000)


class IpStatusIn(BaseModel):
    status: str = Field(pattern="^(warmup|active|paused|retired)$")


class ExternalIn(BaseModel):
    name: str = Field(default="", pattern=r"^[a-z0-9-]{0,30}$")
    title: str = Field(default="", max_length=100)
    host: str = Field(min_length=3, max_length=253, pattern=r"^[A-Za-z0-9.-]+$")
    port: int = Field(default=587, ge=1, le=65535)
    username: str = Field(default="", max_length=200)
    password: str = Field(default="", max_length=500)
    daily_limit: int = Field(default=0, ge=0, le=10_000_000)
    priority: int = Field(default=100, ge=0, le=1000)


class RuleIn(BaseModel):
    stream: str = "*"
    provider: str = "*"
    org_id: int | None = None
    exits: list[dict] = Field(min_length=1, max_length=20)
    enabled: bool = True
    note: str = Field(default="", max_length=300)


class WarmupLimitIn(BaseModel):
    ip_id: int | None = None
    provider: str
    max_per_hour: int | None = Field(default=None, ge=1, le=1_000_000)


class ExitTestIn(BaseModel):
    exit: str = Field(min_length=2, max_length=80)
    domain_id: int
    to: EmailStr


class QueueActionIn(BaseModel):
    node_id: int | None = None
    provider: str = ""
    domain: str = Field(default="", max_length=253)
    tenant: str = Field(default="", max_length=80)
    minutes: int = Field(default=60, ge=1, le=10080)
    reason: str = Field(default="", max_length=200)


class BlockIn(BaseModel):
    exit: str = Field(min_length=2, max_length=80)
    provider: str = "*"
    kind: str = Field(default="block", pattern="^(block|throttle)$")
    max_per_hour: int | None = Field(default=None, ge=1, le=1_000_000)
    hours: float = Field(default=6, gt=0, le=720)
    reason: str = Field(default="", max_length=300)


class MailboxIn(BaseModel):
    provider: str = Field(max_length=20)
    email: EmailStr
    imap_host: str = Field(default="", max_length=253)
    imap_port: int = Field(default=993, ge=1, le=65535)
    username: str = Field(default="", max_length=200)
    password: str = Field(default="", max_length=500)
    enabled: bool = True


class ResumeIn(BaseModel):
    node_id: int
    id: str = Field(min_length=1, max_length=100)


@protected.post("/clients/{org_id}/limit")
def client_limit(org_id: int, body: LimitIn, request: Request) -> dict:
    with pool.connection() as conn:
        if conn.execute("UPDATE organizations SET daily_limit = %s WHERE id = %s",
                        (body.daily_limit, org_id)).rowcount == 0:
            raise DomainError("not_found", 404)
    audit.log_action("client.limit", f"org:{org_id}", body.model_dump(), ip=_ip(request))
    return {"ok": True}


@protected.post("/infra/ips/{ip_id}/status")
def ip_status(ip_id: int, body: IpStatusIn, request: Request) -> dict:
    with pool.connection() as conn:
        if conn.execute(
                """UPDATE ip_addresses SET status = %s,
                       warmup_started_at = CASE WHEN %s = 'warmup' THEN COALESCE(warmup_started_at, CURRENT_DATE)
                                                ELSE warmup_started_at END WHERE id = %s""",
                (body.status, body.status, ip_id)).rowcount == 0:
            raise DomainError("not_found", 404)
    audit.log_action("infra.ip.status", f"ip:{ip_id}", body.model_dump(), ip=_ip(request))
    return {"ok": True}


@protected.post("/infra/ips/{ip_id}/check-ptr")
def ip_check_ptr(ip_id: int, request: Request) -> dict:
    result = routing.check_ptr(ip_id)
    audit.log_action("infra.ip.check_ptr", f"ip:{ip_id}", {"ok": result["ok"]}, ip=_ip(request))
    return result


@protected.get("/infra/external")
def external_list() -> list[dict]:
    return routing.list_external()


@protected.post("/infra/external")
def external_create(body: ExternalIn, request: Request) -> dict:
    if not body.name:
        raise DomainError("invalid", 422)
    result = routing.save_external(None, body.model_dump())
    audit.log_action("infra.ext.create", f"ext:{body.name}", body.model_dump(exclude={"password"}), ip=_ip(request))
    return result


@protected.post("/infra/external/{route_id}")
def external_update(route_id: int, body: ExternalIn, request: Request) -> dict:
    result = routing.save_external(route_id, body.model_dump())
    audit.log_action("infra.ext.update", f"ext:{route_id}",
                     {**body.model_dump(exclude={"password", "name"}), "password_changed": bool(body.password)},
                     ip=_ip(request))
    return result


@protected.post("/infra/external/{route_id}/enabled")
def external_enabled(route_id: int, body: FlagIn, request: Request) -> dict:
    routing.set_external_enabled(route_id, body.value)
    audit.log_action("infra.ext.enabled", f"ext:{route_id}", {"value": body.value}, ip=_ip(request))
    return {"ok": True}


@protected.post("/infra/external/{route_id}/check")
def external_check(route_id: int, request: Request) -> dict:
    result = routing.check_external(route_id)
    audit.log_action("infra.ext.check", f"ext:{route_id}", {"ok": result["ok"]}, ip=_ip(request))
    return result


@protected.delete("/infra/external/{route_id}")
def external_delete(route_id: int, request: Request) -> dict:
    routing.delete_external(route_id)
    audit.log_action("infra.ext.delete", f"ext:{route_id}", ip=_ip(request))
    return {"ok": True}


@protected.post("/infra/warmup-limits")
def warmup_limit(body: WarmupLimitIn, request: Request) -> dict:
    routing.set_warmup_limit(body.ip_id, body.provider, body.max_per_hour)
    audit.log_action("infra.warmup_limit", f"ip:{body.ip_id or 'all'}", body.model_dump(), ip=_ip(request))
    return {"ok": True}


@protected.get("/exits")
def exits() -> dict:
    return routing.exits_overview()


@protected.post("/exits/blocks")
def block_create(body: BlockIn, request: Request) -> dict:
    with pool.connection() as conn:
        if body.exit not in routing.known_exits(conn):
            raise DomainError("unknown_exit", 422)
    block_id = smart.add_block(body.exit, body.provider, body.kind, body.hours, body.reason or "вручную",
                               max_per_hour=body.max_per_hour, auto=False)
    audit.log_action("exit.block", body.exit, body.model_dump(), ip=_ip(request))
    return {"id": block_id}


@protected.post("/exits/blocks/{block_id}/lift")
def block_lift(block_id: int, request: Request) -> dict:
    smart.lift_block(block_id)
    audit.log_action("exit.unblock", f"block:{block_id}", ip=_ip(request))
    return {"ok": True}


@protected.post("/routing/rules")
def rule_create(body: RuleIn, request: Request) -> dict:
    result = routing.save_rule(None, body.stream, body.provider, body.org_id, body.exits, body.enabled, body.note)
    audit.log_action("routing.rule.create", f"rule:{result['id']}", body.model_dump(), ip=_ip(request))
    return result


@protected.post("/routing/rules/{rule_id}")
def rule_update(rule_id: int, body: RuleIn, request: Request) -> dict:
    result = routing.save_rule(rule_id, body.stream, body.provider, body.org_id, body.exits, body.enabled, body.note)
    audit.log_action("routing.rule.update", f"rule:{rule_id}", body.model_dump(), ip=_ip(request))
    return result


@protected.delete("/routing/rules/{rule_id}")
def rule_delete(rule_id: int, request: Request) -> dict:
    routing.delete_rule(rule_id)
    audit.log_action("routing.rule.delete", f"rule:{rule_id}", ip=_ip(request))
    return {"ok": True}


@protected.post("/exits/test")
def exit_test(body: ExitTestIn, request: Request) -> dict:
    """Тестовое письмо строго через выбранный выход. Результат — в «Письмах» (статус и ответ сервера)."""
    with pool.connection() as conn:
        if body.exit not in routing.known_exits(conn):
            raise DomainError("unknown_exit", 422)
    d = domains.get_domain(body.domain_id)
    auth = {"org_id": d["org_id"], "stream": "transactional", "allowed_domains": []}
    payload = {
        "stream": "transactional", "from": {"email": f"no-reply@{d['domain']}", "name": d["org_name"]},
        "to": [{"email": body.to, "name": ""}], "subject": f"Проверка выхода {body.exit} — Почтарь",
        "text": f"Тестовое письмо через выход {body.exit}.",
        "html": f"<p>Тестовое письмо через выход <b>{body.exit}</b>.</p>",
        "tags": ["test", "exit-test"], "metadata": {"exit": body.exit},
    }
    result = sending.send_message(auth, payload, source="test", exit_name=body.exit)
    audit.log_action("exit.test", body.exit, {"to": body.to, "message": result[0].get("id")}, ip=_ip(request))
    return result[0]


@protected.get("/queues")
def queue_list() -> list[dict]:
    return routing.queues()


@protected.post("/queues/suspend")
def queue_suspend(body: QueueActionIn, request: Request) -> dict:
    result = routing.suspend(body.node_id, body.provider, body.domain, body.tenant, body.minutes, body.reason)
    audit.log_action("queue.suspend", body.provider or body.domain or body.tenant, body.model_dump(), ip=_ip(request))
    return result


@protected.post("/queues/resume")
def queue_resume(body: ResumeIn, request: Request) -> dict:
    routing.resume(body.node_id, body.id)
    audit.log_action("queue.resume", f"node:{body.node_id}", body.model_dump(), ip=_ip(request))
    return {"ok": True}


@protected.post("/queues/bounce")
def queue_bounce(body: QueueActionIn, request: Request) -> dict:
    result = routing.bounce(body.node_id, body.provider, body.domain, body.tenant, body.reason)
    audit.log_action("queue.bounce", body.provider or body.domain or body.tenant, body.model_dump(), ip=_ip(request))
    return result


# ---------- Репутация ----------

@protected.get("/reputation")
def reputation_overview() -> dict:
    return reputation.overview()


@protected.post("/reputation/dnsbl/check")
def reputation_dnsbl(request: Request) -> dict:
    result = reputation.check_dnsbl()
    audit.log_action("reputation.dnsbl_check", "all", result, ip=_ip(request))
    return result


@protected.post("/reputation/mailboxes")
def mailbox_create(body: MailboxIn, request: Request) -> dict:
    result = reputation.save_mailbox(None, body.model_dump())
    audit.log_action("reputation.mailbox.create", body.email, body.model_dump(exclude={"password"}), ip=_ip(request))
    return result


@protected.post("/reputation/mailboxes/{mailbox_id}")
def mailbox_update(mailbox_id: int, body: MailboxIn, request: Request) -> dict:
    result = reputation.save_mailbox(mailbox_id, body.model_dump())
    audit.log_action("reputation.mailbox.update", f"mailbox:{mailbox_id}",
                     {**body.model_dump(exclude={"password"}), "password_changed": bool(body.password)}, ip=_ip(request))
    return result


@protected.delete("/reputation/mailboxes/{mailbox_id}")
def mailbox_delete(mailbox_id: int, request: Request) -> dict:
    reputation.delete_mailbox(mailbox_id)
    audit.log_action("reputation.mailbox.delete", f"mailbox:{mailbox_id}", ip=_ip(request))
    return {"ok": True}


@protected.post("/reputation/mailboxes/{mailbox_id}/check")
def mailbox_check(mailbox_id: int, request: Request) -> dict:
    result = reputation.check_mailbox(mailbox_id)
    audit.log_action("reputation.mailbox.check", f"mailbox:{mailbox_id}", {"ok": result["ok"]}, ip=_ip(request))
    return result


@protected.post("/reputation/placement/run")
def placement_run(request: Request) -> dict:
    result = reputation.run_placement(force=True)
    audit.log_action("reputation.placement.run", "all", result, ip=_ip(request))
    return result


@protected.post("/reputation/placement/check")
def placement_check(request: Request) -> dict:
    return reputation.check_placement()


@protected.post("/reputation/google/fetch")
def google_fetch(request: Request) -> dict:
    result = reputation.fetch_google_postmaster()
    audit.log_action("reputation.google_fetch", "google", result, ip=_ip(request))
    return result


# ---------- Настройки платформы (app_settings) ----------
# Только известные ключи; секреты (появятся на этапе 7) отдаются замаскированными
SETTINGS = {
    "registration_open": "Открытая регистрация (1 — да, 0 — нет)",
    "system_org_id": "Организация, от имени которой уходят служебные письма (коды, приглашения)",
    "system_from_email": "Адрес служебных писем, например no-reply@pochtar.org (домен подтверждён у этой организации)",
    "admin_email": "Почта для кода входа в админку (пусто — вход только по паролю)",
    "autopause_ip_bounce_pct": "Автопауза IP у провайдера: доля отказов за час, %",
    "autopause_ip_min_sent": "…если отправлено с IP этому провайдеру за час не меньше",
    "autopause_org_bounce_pct": "Автопауза клиента: доля жёстких отказов за сутки, %",
    "autopause_org_complaint_pct": "Автопауза клиента: доля жалоб за сутки, %",
    "autopause_org_min_sent": "…если клиент отправил за сутки не меньше",
    "smart_enabled": "Умная отправка: снимать выход у провайдера при блоках и тормозить при «слишком быстро» (1/0)",
    "smart_block_hours": "…на сколько часов снимать выход при блоке",
    "smart_block_min": "…сколько ответов «блок/спам» за 15 минут нужно для снятия",
    "smart_throttle_min": "…сколько ответов «слишком быстро» за 15 минут нужно для тормоза",
    "failover_transactional": "Запасной выход транзакционных писем (пул или ext-…), если основной не принимают",
    "failover_bulk": "Запасной выход рассылок (пул или ext-…), если основной не принимают",
    "failover_attempts": "…после скольких временных отказов переводить письмо на запасной выход",
    "warmup_auto": "Автопрогрев IP: раз в сутки поднимать потолки при хороших показателях (1/0)",
    "warmup_growth_pct": "…на сколько процентов поднимать потолок за сутки",
    "warmup_target_per_hour": "…потолок (писем в час), после которого IP считается прогретым",
    "dnsbl_enabled": "Проверка IP и доменов по чёрным спискам раз в час (1/0)",
    "placement_interval_hours": "Как часто слать проверочные письма в свои ящики, часов (0 — выключено)",
    "gpt_client_id": "Google Postmaster Tools: OAuth client ID",
    "gpt_client_secret": "Google Postmaster Tools: OAuth client secret",
    "gpt_refresh_token": "Google Postmaster Tools: refresh token (доступ postmaster.readonly)",
    "preflight_enabled": "Проверка массовых рассылок перед отправкой (1/0)",
    "preflight_min_score": "…минимальная оценка письма (0–100), ниже — не отправляем",
    "preflight_max_kb": "…максимальный вес письма, КБ",
    "rspamd_url": "Адрес rspamd для проверки на спам, например http://rspamd:11333 (пусто — без него)",
    "rspamd_reject_score": "…сколько баллов rspamd — блок рассылки",
    "review_daily_limit": "Лимит писем в сутки для клиента «на проверке»",
    "client_start_limit": "Стартовый суточный лимит нового клиента",
    "client_limit_growth_pct": "Рост лимита хорошего клиента за сутки, %",
    "client_limit_max": "…до какого лимита растить автоматически",
    "client_good_score": "…минимальная оценка клиента (0–100) для роста лимита",
    "new_client_trust": "Новые клиенты попадают в пулы: start — стартовые, trusted — основные",
    "trust_auto": "Переводить клиентов между стартовыми и основными пулами по рейтингу (1/0)",
    "trust_min_days": "Доверие: в стартовом пуле не меньше, дней (с регистрации)",
    "trust_min_delivered": "…и доставлено за 30 дней не меньше, писем",
    "trust_min_score": "…и оценка за 30 дней не ниже (0–100) — тогда в доверенные",
    "trust_drop_score": "Доверие: оценка за 7 дней ниже этой (0–100) — обратно в стартовый пул",
    "trust_drop_min_sent": "…если за 7 дней писем не меньше",
    "default_tariff_id": "Тариф по умолчанию для новых клиентов (номер тарифа, пусто — без тарифа)",
    "yookassa_shop_id": "ЮKassa: shopId",
    "yookassa_secret_key": "ЮKassa: секретный ключ",
    "yookassa_vat_code": "ЮKassa: код НДС для чека (1 — без НДС)",
    "topup_min_rub": "Минимальное пополнение баланса, ₽",
}
# хранятся зашифрованными, в админку отдаются маской
SECRET_SETTINGS = {"gpt_client_secret", "gpt_refresh_token", "yookassa_secret_key"}
MASK = "••••••"


class TestMailIn(BaseModel):
    to: EmailStr


class SettingsIn(BaseModel):
    values: dict[str, str]


@protected.get("/settings")
def settings_get() -> dict:
    def shown(k: str) -> str:
        v = get_setting(k)
        return (MASK if v else "") if k in SECRET_SETTINGS else v
    return {"items": [{"key": k, "label": label, "value": shown(k)} for k, label in SETTINGS.items()],
            "mail_ready": system_mail.configured()}


@protected.post("/settings")
def settings_save(body: SettingsIn, request: Request) -> dict:
    values = {k: v.strip()[:2000] for k, v in body.values.items() if k in SETTINGS}
    for k in SECRET_SETTINGS & values.keys():
        if values[k] == MASK:
            del values[k]          # не меняли
        else:
            values[k] = encrypt_secret(values[k])
    set_settings(values)
    audit.log_action("settings.save", "app_settings",
                     {k: ("(изменён)" if k in SECRET_SETTINGS else v) for k, v in values.items()}, ip=_ip(request))
    return {"ok": True}


@protected.post("/settings/test-mail")
def settings_test_mail(body: TestMailIn, request: Request) -> dict:
    ok = system_mail.send(body.to, "Проверка служебной почты", ["Служебные письма платформы уходят. Всё работает."])
    audit.log_action("settings.test_mail", body.to, {"ok": ok}, ip=_ip(request))
    return {"ok": ok}


# ---------- Главная, серверы и схема потоков ----------

class ServerIn(BaseModel):
    ip: str = Field(min_length=7, max_length=45)
    ssh_port: int = Field(default=22, ge=1, le=65535)
    pool: str = Field(default="bulk", max_length=20)
    hostname: str = Field(default="", max_length=200)
    title: str = Field(default="", max_length=100)


class LinkIn(BaseModel):
    exit: str = Field(min_length=1, max_length=80)
    weight: int = Field(ge=0, le=1000)


class FlowIn(BaseModel):
    links: list[LinkIn] = Field(min_length=1, max_length=30)


class FailoverIn(BaseModel):
    stream: str = Field(default="transactional", max_length=20)
    exit: str = Field(default="", max_length=80)


class PoolIn(BaseModel):
    pool: str = Field(min_length=1, max_length=20)


class WarmupIn(BaseModel):
    force: bool = False


@protected.get("/dashboard")
def dashboard() -> dict:
    return servers.dashboard()


@protected.post("/alerts/{alert_id}/resolve")
def alert_resolve(alert_id: int, request: Request) -> dict:
    servers.resolve_alert(alert_id)
    audit.log_action("alert.resolve", f"alert:{alert_id}", ip=_ip(request))
    return {"ok": True}


@protected.get("/servers")
def servers_page() -> dict:
    return servers.servers_page()


@protected.post("/servers")
def server_add(body: ServerIn, request: Request) -> dict:
    res = servers.create_install(body.ip, body.ssh_port, body.pool, body.hostname, body.title)
    audit.log_action("server.install", body.ip, {**body.model_dump(), **res}, ip=_ip(request))
    return res


@protected.post("/servers/{install_id}/retry")
def server_retry(install_id: int, request: Request) -> dict:
    servers.retry_install(install_id)
    audit.log_action("server.retry", f"install:{install_id}", ip=_ip(request))
    return {"ok": True}


@protected.delete("/servers/{install_id}")
def server_delete(install_id: int, request: Request) -> dict:
    servers.delete_install(install_id)
    audit.log_action("server.install_delete", f"install:{install_id}", ip=_ip(request))
    return {"ok": True}


@protected.post("/servers/{install_id}/dns-check")
def server_dns(install_id: int) -> dict:
    return servers.check_dns(install_id)


@protected.post("/nodes/{node_id}/warmup")
def node_warmup(node_id: int, body: WarmupIn, request: Request) -> dict:
    res = servers.start_warmup(node_id, body.force)
    audit.log_action("node.warmup", f"node:{node_id}", {**res, "force": body.force}, ip=_ip(request))
    return res


@protected.get("/flow")
def flow() -> dict:
    return servers.flow()


@protected.post("/flow/failover")
def flow_failover(body: FailoverIn, request: Request) -> dict:
    servers.set_failover(body.stream, body.exit)
    audit.log_action("flow.failover", body.stream, {"exit": body.exit or "(нет)"}, ip=_ip(request))
    return {"ok": True}


@protected.post("/flow/{stream}")
def flow_save(stream: str, body: FlowIn, request: Request) -> dict:
    res = servers.save_stream_links(stream, [x.model_dump() for x in body.links])
    audit.log_action("flow.save", stream, {"links": [x.model_dump() for x in body.links]}, ip=_ip(request))
    return {"ok": True, "rule": res}


class OwnerIn(BaseModel):
    org_id: int | None = None


@protected.post("/nodes/{node_id}/owner")
def node_owner(node_id: int, body: OwnerIn, request: Request) -> dict:
    servers.set_node_owner(node_id, body.org_id)
    audit.log_action("node.owner", f"node:{node_id}", body.model_dump(), ip=_ip(request))
    return {"ok": True}


@protected.post("/infra/ips/{ip_id}/pool")
def ip_pool(ip_id: int, body: PoolIn, request: Request) -> dict:
    servers.set_ip_pool(ip_id, body.pool)
    audit.log_action("ip.pool", f"ip:{ip_id}", body.model_dump(), ip=_ip(request))
    return {"ok": True}


router.include_router(protected)
