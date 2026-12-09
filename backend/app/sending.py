"""Отправка через HTTP API: проверки → письмо в журнал → передача в KumoMTA (inject).

Одно письмо = один получатель = одна строка messages. Сырое письмо (RFC 822) храним сжатым
в message_bodies: если MTA недоступен, задача inject_message передаст его позже.
DKIM-подпись, envelope-from (bounce-домен) и выбор IP делает KumoMTA — см. mta/policy/init.lua.
"""
import base64
import json
import logging
import random
import re
import secrets
import urllib.error
import urllib.request
import zlib
from email.message import EmailMessage
from email.policy import SMTP as SMTP_POLICY
from email.utils import format_datetime, formataddr
from datetime import datetime, timezone

from psycopg.types.json import Jsonb

from app import billing, clients, preflight, scheduling, stats, suppressions, templates, tracking, unsubscribe, webhooks
from app.config import settings
from app.credentials import STREAMS
from app.db import pool
from app.domains import verified_domains
from app.errors import DomainError

log = logging.getLogger("app.sending")
MAX_RECIPIENTS = 50
MAX_SIZE = 10 * 1024 * 1024


def new_public_id() -> str:
    return "msg_" + secrets.token_hex(16)


def _domain_of(email: str) -> str:
    return email.rsplit("@", 1)[-1].lower() if "@" in email else ""


def _clean_header(value: str) -> str:
    return " ".join(value.replace("\r", " ").replace("\n", " ").split())


def build_mime(*, public_id: str, org_id: int, stream: str, from_email: str, from_name: str,
               to_email: str, to_name: str, subject: str, html: str, text: str, reply_to: str,
               headers: dict[str, str], unsubscribe_url: str, exit_name: str = "") -> bytes:
    msg = EmailMessage()
    msg["From"] = formataddr((_clean_header(from_name), from_email)) if from_name else from_email
    msg["To"] = formataddr((_clean_header(to_name), to_email)) if to_name else to_email
    msg["Subject"] = _clean_header(subject)
    msg["Date"] = format_datetime(datetime.now(timezone.utc))
    msg["Message-ID"] = f"<{public_id.removeprefix('msg_')}@{_domain_of(from_email)}>"
    if reply_to:
        msg["Reply-To"] = reply_to
    if unsubscribe_url:
        msg["List-Unsubscribe"] = f"<{unsubscribe_url}>"
        msg["List-Unsubscribe-Post"] = "List-Unsubscribe=One-Click"
    for name, value in headers.items():
        msg[name] = _clean_header(value)
    # служебные заголовки: X-Pochtar-Id остаётся в письме, Org/Stream KumoMTA вырезает
    msg["X-Pochtar-Id"] = public_id
    msg["X-Pochtar-Org"] = str(org_id)
    msg["X-Pochtar-Stream"] = stream
    if exit_name:
        msg["X-Pochtar-Exit"] = exit_name   # тест выхода из админки: KumoMTA шлёт строго через него
    if text:
        msg.set_content(text)
        if html:
            msg.add_alternative(html, subtype="html")
    else:
        msg.set_content(html or " ", subtype="html")
    return msg.as_bytes(policy=SMTP_POLICY)


_RESERVED = {"from", "to", "cc", "bcc", "subject", "date", "message-id", "reply-to", "sender",
             "return-path", "dkim-signature", "received", "content-type", "content-transfer-encoding",
             "mime-version", "list-unsubscribe", "list-unsubscribe-post"}


def _check_custom_headers(headers: dict[str, str]) -> None:
    for name in headers:
        low = name.lower()
        if low in _RESERVED or low.startswith("x-pochtar") or not name.replace("-", "").isalnum():
            raise DomainError("bad_header", 422)


def _check_limits(conn, org_id: int, count: int) -> None:
    clients.admit(conn, org_id, count)   # статус, суточный лимит (на проверке — меньше)


def _personalize(body: str, unsub: str) -> str:
    return body.replace(preflight.UNSUB_PLACEHOLDER, unsub) if body and unsub else body


class PreflightFailed(DomainError):
    def __init__(self, result: dict) -> None:
        super().__init__("preflight_failed", 422)
        self.result = result


def send_message(auth: dict, data: dict, idempotency_key: str = "", source: str = "api",
                 exit_name: str = "") -> list[dict]:
    """auth — результат verify_api_key (или собранный админкой для тестового письма).
    data — проверенное pydantic-тело (dict). Возвращает [{id, to, status}] по получателям."""
    org_id = auth["org_id"]
    stream = data.get("stream") or auth["stream"]
    if stream not in STREAMS:
        raise DomainError("bad_stream", 422)
    if auth.get("stream") and stream != auth["stream"]:
        raise DomainError("stream_mismatch", 403)   # ключ потока «transactional» не шлёт массовые и наоборот

    from_email = data["from"]["email"].strip()
    from_domain = _domain_of(from_email)
    if from_domain not in verified_domains(org_id):
        raise DomainError("domain_not_verified", 422)
    if auth.get("allowed_domains") and from_domain not in auth["allowed_domains"]:
        raise DomainError("domain_not_allowed", 403)
    # шаблон: тема и тело из сохранённой версии
    tpl = None
    if data.get("template"):
        with pool.connection() as conn:
            tpl = templates.resolve(conn, org_id, data["template"], data.get("template_version"))
        data = {**data, "subject": tpl["subject"], "html": tpl["html"], "text": tpl["text"]}
    if not str(data.get("subject") or "").strip():
        raise DomainError("invalid", 422)
    if not data.get("html") and not data.get("text"):
        raise DomainError("empty_body", 422)

    recipients = data["to"]
    base_vars = data.get("variables") or {}
    use_vars = bool(tpl or base_vars or any(r.get("variables") for r in recipients))
    track = data.get("track") or {}
    send_at = scheduling.parse_send_at(data.get("send_at"))

    def content_for(rcpt: dict) -> dict:
        if not use_vars:
            return {"subject": data["subject"], "html": data.get("html") or "", "text": data.get("text") or ""}
        variables = {"email": rcpt["email"], "name": rcpt.get("name") or "", **base_vars, **(rcpt.get("variables") or {})}
        return templates.render(data["subject"], data.get("html") or "", data.get("text") or "", variables)

    if not 1 <= len(recipients) <= MAX_RECIPIENTS:
        raise DomainError("too_many_recipients", 422)
    headers = data.get("headers") or {}
    _check_custom_headers(headers)
    tags = [t.strip()[:64] for t in (data.get("tags") or []) if t.strip()][:10]
    metadata = data.get("metadata") or {}
    idem = idempotency_key.strip()[:200]
    paid = source not in ("test", "system")

    # массовая рассылка: проверка содержимого до приёма (результат кэшируется на сутки)
    if stream == "bulk" and paid:
        sample = content_for(recipients[0])
        check = preflight.check(org_id, subject=sample["subject"], html=sample["html"],
                                text=sample["text"], has_unsubscribe=bool(data.get("unsubscribe_url")))
        if not check["ok"]:
            raise PreflightFailed(check)

    results, to_inject = [], []
    with pool.connection() as conn, conn.transaction():
        if idem:
            existing = conn.execute(
                """SELECT public_id, to_email, status FROM messages WHERE org_id = %s AND idempotency_key = %s
                   AND created_at > NOW() - INTERVAL '24 hours' ORDER BY id""",
                (org_id, idem),
            ).fetchall()
            if existing:
                return [{"id": r["public_id"], "to": r["to_email"], "status": r["status"]} for r in existing]
        blocked = suppressions.suppressed_set(conn, org_id, [r["email"] for r in recipients], stream)
        if len(blocked) >= len({r["email"].strip().lower() for r in recipients}):
            raise DomainError("suppressed", 422)
        _check_limits(conn, org_id, len(recipients) - len(blocked))
        when_by_email = {}
        if send_at == "optimal":
            when_by_email = scheduling.optimal_times(conn, org_id, [r["email"] for r in recipients])
        for rcpt in recipients:
            to_email = rcpt["email"].strip()
            if to_email.lower() in blocked:
                stats.bump(conn, org_id, stream, "suppressed")
                results.append({"id": None, "to": to_email, "status": "suppressed"})
                continue
            public_id = new_public_id()
            unsub = data.get("unsubscribe_url") or ""
            if not unsub and stream == "bulk":
                unsub = unsubscribe.url_for(public_id)   # массовым письмам отписка обязательна (Gmail, Mail.ru)
            link = unsub or unsubscribe.url_for(public_id)
            content = content_for(rcpt)
            html = _personalize(content["html"], link)
            if track.get("opens") or track.get("clicks"):
                html = tracking.rewrite(html, public_id, opens=bool(track.get("opens")),
                                        clicks=bool(track.get("clicks")), skip=(link,))
            when = when_by_email.get(to_email.lower()) if send_at == "optimal" else send_at
            raw = build_mime(public_id=public_id, org_id=org_id, stream=stream, from_email=from_email,
                             from_name=data["from"].get("name") or "", to_email=to_email,
                             to_name=rcpt.get("name") or "", subject=content["subject"],
                             html=html,
                             text=_personalize(content["text"], link), reply_to=data.get("reply_to") or "",
                             headers=headers,
                             unsubscribe_url=unsub, exit_name=exit_name)
            if len(raw) > MAX_SIZE:
                raise DomainError("too_large", 413)
            row = conn.execute(
                """INSERT INTO messages (public_id, org_id, stream, source, api_key_id, idempotency_key, from_email,
                          from_domain, to_email, to_domain, subject, tags, metadata, size_bytes, status, send_at,
                          template_id, template_version)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id""",
                (public_id, org_id, stream, source, auth.get("api_key_id"), idem, from_email, from_domain,
                 to_email, _domain_of(to_email), _clean_header(content["subject"])[:500], tags, Jsonb(metadata),
                 len(raw), "scheduled" if when else "queued", when,
                 tpl["template_id"] if tpl else None, tpl["version"] if tpl else None),
            ).fetchone()
            conn.execute("INSERT INTO message_bodies (message_id, raw) VALUES (%s, %s)", (row["id"], zlib.compress(raw)))
            conn.execute("INSERT INTO message_events (message_id, org_id, type) VALUES (%s, %s, 'accepted')",
                         (row["id"], org_id))
            stats.bump(conn, org_id, stream, "accepted")
            if when:
                results.append({"id": public_id, "to": to_email, "status": "scheduled", "send_at": when.isoformat()})
            else:
                to_inject.append(row["id"])
                results.append({"id": public_id, "to": to_email, "status": "queued"})
        if paid:
            billing.charge(conn, org_id, sum(1 for r in results if r["id"]))   # не хватает денег — откат, no_balance

    for message_id in to_inject:
        if not inject(message_id):
            queue_inject(message_id, org_id)
    return results


# Узел недоступен (или личный сервер клиента выключен, а запас не разрешён) — повторяем около 7 часов
# (30 с, 1, 2, 4… мин, дальше каждые 30 мин), потом письмо «не отправлено».
INJECT_ATTEMPTS = 20


def queue_inject(message_id: int, org_id: int, priority: int = 1) -> None:
    from app.jobs import enqueue  # noqa: PLC0415
    enqueue("inject_message", {"message_id": message_id}, org_id=org_id, priority=priority,
            dedupe_key=f"inject:{message_id}", max_attempts=INJECT_ATTEMPTS)


# ---------- Передача в KumoMTA ----------

def _by_weight(nodes: list[dict], weights: dict[str, int]) -> list[dict]:
    """Порядок попыток: сначала узлы с живыми IP, вероятность пропорциональна числу адресов."""
    pending = list(nodes)
    ordered = []
    while pending:
        total = sum(max(int(weights.get(n["name"], 0) or 0), 0) for n in pending)
        if total <= 0:
            ordered.extend(pending)
            break
        pick = random.randrange(total)
        for i, node in enumerate(pending):
            pick -= max(int(weights.get(node["name"], 0) or 0), 0)
            if pick < 0:
                ordered.append(pending.pop(i))
                break
    return ordered


def _live_ip_weights(names: list[str]) -> dict[str, int]:
    if not names:
        return {}
    with pool.connection() as conn:
        rows = conn.execute(
            """SELECT n.name, COUNT(a.id)::int AS ips
               FROM mta_nodes n
               LEFT JOIN ip_addresses a ON a.node_id = n.id AND a.status IN ('warmup', 'active')
               WHERE n.name = ANY(%s)
               GROUP BY n.name""",
            (names,),
        ).fetchall()
    return {r["name"]: r["ips"] for r in rows}


def _mta_nodes(org_id: int | None = None) -> list[dict]:
    """Узлы для передачи письма. У клиента есть личный сервер — только он, а общие узлы — запасом, если клиент
    это разрешил (own_fallback = shared). Личные серверы других клиентов не трогаем.
    Общие узлы с живыми IP идут первыми, вес — число таких IP: письмо принимается в одном месте,
    а узел отправки выбирается здесь."""
    with pool.connection() as conn:
        nodes = conn.execute(
            """SELECT name, api_url, org_id, enabled FROM mta_nodes
               ORDER BY last_seen_at DESC NULLS LAST, id""").fetchall()
        has_own = bool(org_id) and any(n["org_id"] == org_id for n in nodes)
        fallback = "shared"
        if has_own:
            row = conn.execute("SELECT own_fallback FROM organizations WHERE id = %s", (org_id,)).fetchone()
            fallback = row["own_fallback"] if row else "wait"
    shared = [n for n in nodes if n["enabled"] and n["org_id"] is None]
    weights = _live_ip_weights([n["name"] for n in shared])
    capable = [n for n in shared if weights.get(n["name"], 0) > 0]
    idle = [n for n in shared if weights.get(n["name"], 0) <= 0]
    shared = _by_weight(capable, weights) + idle
    if has_own:
        own = [n for n in nodes if n["enabled"] and n["org_id"] == org_id]
        return own + (shared if fallback == "shared" else [])   # пусто — письмо ждёт, повтор позже
    if not shared and settings.mta_api_url:
        shared = [{"name": "default", "api_url": settings.mta_api_url}]
    return shared


def _post_inject(api_url: str, envelope_sender: str, recipient: str, raw: bytes) -> dict:
    body = json.dumps({
        "envelope_sender": envelope_sender,
        "content": raw.decode("utf-8", "replace"),   # MIME уже в 7bit: base64/QP и RFC 2047
        "recipients": [{"email": recipient}],
    }).encode()
    token = base64.b64encode(f"pochtar:{settings.mta_secret}".encode()).decode()
    req = urllib.request.Request(f"{api_url.rstrip('/')}/api/inject/v1", data=body, method="POST",
                                 headers={"Content-Type": "application/json", "Authorization": f"Basic {token}"})
    with urllib.request.urlopen(req, timeout=15) as resp:  # noqa: S310 — адрес из нашей БД/env
        return json.loads(resp.read() or b"{}")


def inject(message_id: int) -> bool:
    """True — письмо в очереди MTA (или уже было передано). False — повторить позже."""
    with pool.connection() as conn:
        row = conn.execute(
            """SELECT m.id, m.org_id, m.to_email, m.from_domain, m.injected_at, m.send_at, d.bounce_host, b.raw
               FROM messages m JOIN message_bodies b ON b.message_id = m.id
               LEFT JOIN sending_domains d ON lower(d.domain) = m.from_domain
               WHERE m.id = %s""",
            (message_id,),
        ).fetchone()
    if row is None:
        raise DomainError("not_found")
    if row["injected_at"] is not None:
        return True
    raw = zlib.decompress(row["raw"])
    if row["send_at"] is not None:
        raw = _fresh_date(raw)   # отложенное письмо: дата — момент отправки, а не приёма
    sender = f"bounce@{row['bounce_host'] or row['from_domain']}"
    for node in _mta_nodes(row["org_id"]):
        try:
            res = _post_inject(node["api_url"], sender, row["to_email"], raw)
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            log.warning("inject %s через %s: %s", message_id, node["name"], exc)
            continue
        if res.get("success_count", 0) >= 1:
            with pool.connection() as conn:
                conn.execute("UPDATE messages SET injected_at = NOW(), mta_node = %s, updated_at = NOW() WHERE id = %s",
                             (node["name"], message_id))
            return True
        log.warning("inject %s отклонён %s: %s", message_id, node["name"], res.get("errors"))
        _mark_failed(message_id, row["org_id"], "; ".join(map(str, res.get("errors") or []))[:500] or "rejected by MTA")
        return True
    return False


_DATE_RE = re.compile(rb"^Date: [^\r\n]*", re.M)


def _fresh_date(raw: bytes) -> bytes:
    head, sep, body = raw.partition(b"\r\n\r\n")
    head = _DATE_RE.sub(b"Date: " + format_datetime(datetime.now(timezone.utc)).encode(), head, count=1)
    return head + sep + body


def _mark_failed(message_id: int, org_id: int, reason: str) -> None:
    with pool.connection() as conn:
        msg = conn.execute(
            """UPDATE messages SET status = 'failed', last_response = %s, updated_at = NOW()
               WHERE id = %s AND status NOT IN ('failed', 'delivered', 'bounced')
               RETURNING id, public_id, org_id, stream, to_email, tags, metadata""",
            (reason, message_id)).fetchone()
        if msg is None:
            return
        conn.execute("INSERT INTO message_events (message_id, org_id, type, response) VALUES (%s, %s, 'failed', %s)",
                     (message_id, org_id, reason))
        stats.bump(conn, org_id, msg["stream"], "failed")
        webhooks.emit(conn, org_id, "failed", msg)


mark_failed = _mark_failed


def inject_job(job: dict) -> dict:
    """Задача воркера: MTA был недоступен — пробуем снова (ретраи и экспонента — в jobs.fail)."""
    message_id = job["payload"]["message_id"]
    if inject(message_id):
        return {"ok": True}
    if job["attempts"] >= job["max_attempts"]:
        with pool.connection() as conn:
            org = conn.execute("SELECT org_id FROM messages WHERE id = %s", (message_id,)).fetchone()
        if org:
            _mark_failed(message_id, org["org_id"], "MTA недоступен")
    raise DomainError("mta_unavailable")


# ---------- Журнал ----------

def list_messages(org_id: int | None = None, q: str = "", status: str = "", limit: int = 100,
                  before_id: int | None = None) -> list[dict]:
    q = q.strip()
    with pool.connection() as conn:
        return conn.execute(
            """SELECT m.id, m.public_id, m.org_id, o.name AS org_name, m.stream, m.source, m.from_email, m.to_email,
                      m.subject, m.tags, m.status, m.last_response, m.egress, m.attempts, m.created_at, m.updated_at
               FROM messages m JOIN organizations o ON o.id = m.org_id
               WHERE (%(org)s::bigint IS NULL OR m.org_id = %(org)s)
                 AND (%(status)s = '' OR m.status = %(status)s)
                 AND (%(before)s::bigint IS NULL OR m.id < %(before)s)
                 AND (%(q)s = '' OR lower(m.to_email) = lower(%(q)s) OR m.public_id = %(q)s
                      OR m.subject ILIKE '%%' || %(q)s || '%%' OR %(q)s = ANY (m.tags))
               ORDER BY m.id DESC LIMIT %(limit)s""",
            {"org": org_id, "status": status, "before": before_id, "q": q, "limit": min(limit, 500)},
        ).fetchall()


def get_message(public_id: str, org_id: int | None = None) -> dict:
    with pool.connection() as conn:
        msg = conn.execute(
            """SELECT m.*, o.name AS org_name FROM messages m JOIN organizations o ON o.id = m.org_id
               WHERE m.public_id = %s AND (%s::bigint IS NULL OR m.org_id = %s)""",
            (public_id, org_id, org_id),
        ).fetchone()
        if msg is None:
            raise DomainError("not_found", 404)
        events = conn.execute(
            "SELECT type, response, smtp_code, egress, peer, details, occurred_at FROM message_events "
            "WHERE message_id = %s ORDER BY occurred_at, id", (msg["id"],)).fetchall()
    return {**msg, "events": events}

