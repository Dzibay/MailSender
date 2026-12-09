"""Вебхуки клиентов.

POST на URL клиента, тело {"events": [...]} (до 100 событий), заголовок
  X-Pochtar-Signature: t=<unix>,v1=<hex(HMAC-SHA256(secret, f"{t}.{body}"))>
Ответ 2xx — доставлено. Иначе повтор через 1м, 5м, 30м, 2ч, 6ч, 24ч; после — вебхук выключается
и админу уходит тревога.
"""
import hashlib
import hmac
import ipaddress
import json
import logging
import secrets
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

from psycopg.types.json import Jsonb

from app.alerts import raise_alert, resolve_alert
from app.db import pool
from app.errors import DomainError
from app.token_crypto import decrypt_secret, encrypt_secret

log = logging.getLogger("app.webhooks")

EVENT_TYPES = ("delivered", "bounced", "deferred", "failed", "complained", "unsubscribed", "suppressed",
               "opened", "clicked")
DEFAULT_EVENTS = ["delivered", "bounced", "failed", "complained", "unsubscribed"]
RETRY_DELAYS = [60, 300, 1800, 7200, 21600, 86400]   # 1м 5м 30м 2ч 6ч 24ч
BATCH = 100
_UA = "Pochtar-Webhooks/1.0"


# ---------- Проверка адреса (не даём стучаться во внутреннюю сеть) ----------

def _check_url(url: str) -> str:
    url = url.strip()
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("https", "http") or not parsed.hostname or len(url) > 2000:
        raise DomainError("bad_url", 422)
    return url


def _public_host(host: str) -> bool:
    try:
        infos = socket.getaddrinfo(host, None)
    except OSError:
        return False
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
            return False
    return True


# ---------- Управление ----------

def create(org_id: int, url: str, events: list[str] | None = None) -> dict:
    url = _check_url(url)
    events = sorted(set(events or DEFAULT_EVENTS))
    if not events or any(e not in EVENT_TYPES for e in events):
        raise DomainError("invalid", 422)
    secret = "whsec_" + secrets.token_urlsafe(24)
    with pool.connection() as conn:
        if conn.execute("SELECT 1 FROM organizations WHERE id = %s", (org_id,)).fetchone() is None:
            raise DomainError("not_found", 404)
        row = conn.execute("INSERT INTO webhooks (org_id, url, secret_enc, events) VALUES (%s, %s, %s, %s) RETURNING id",
                           (org_id, url, encrypt_secret(secret), events)).fetchone()
    return {"id": row["id"], "secret": secret}


def update(webhook_id: int, org_id: int | None, *, url: str | None = None, events: list[str] | None = None,
           enabled: bool | None = None) -> None:
    if url is not None:
        url = _check_url(url)
    if events is not None and (not events or any(e not in EVENT_TYPES for e in events)):
        raise DomainError("invalid", 422)
    with pool.connection() as conn:
        cur = conn.execute(
            """UPDATE webhooks SET url = COALESCE(%s, url), events = COALESCE(%s, events),
                      enabled = COALESCE(%s, enabled),
                      disabled_reason = CASE WHEN %s IS TRUE THEN '' ELSE disabled_reason END
               WHERE id = %s AND (%s::bigint IS NULL OR org_id = %s)""",
            (url, sorted(set(events)) if events else None, enabled, enabled, webhook_id, org_id, org_id))
        if cur.rowcount == 0:
            raise DomainError("not_found", 404)
        if enabled:
            # включили обратно — недоставленное за время простоя отправим сразу
            conn.execute("UPDATE webhook_outbox SET next_at = NOW() WHERE webhook_id = %s AND status = 'pending'",
                         (webhook_id,))
            resolve_alert(f"webhook:{webhook_id}")


def delete(webhook_id: int, org_id: int | None) -> None:
    with pool.connection() as conn:
        if conn.execute("DELETE FROM webhooks WHERE id = %s AND (%s::bigint IS NULL OR org_id = %s)",
                        (webhook_id, org_id, org_id)).rowcount == 0:
            raise DomainError("not_found", 404)


def reveal_secret(webhook_id: int, org_id: int | None) -> str:
    with pool.connection() as conn:
        row = conn.execute("SELECT secret_enc FROM webhooks WHERE id = %s AND (%s::bigint IS NULL OR org_id = %s)",
                           (webhook_id, org_id, org_id)).fetchone()
    if row is None:
        raise DomainError("not_found", 404)
    return decrypt_secret(row["secret_enc"])


def list_webhooks(org_id: int | None = None) -> list[dict]:
    with pool.connection() as conn:
        return conn.execute(
            """SELECT w.id, w.org_id, o.name AS org_name, w.url, w.events, w.enabled, w.disabled_reason,
                      w.last_success_at, w.last_error, w.created_at,
                      (SELECT COUNT(*) FROM webhook_outbox x WHERE x.webhook_id = w.id AND x.status = 'pending')::int
                          AS pending
               FROM webhooks w JOIN organizations o ON o.id = w.org_id
               WHERE %s::bigint IS NULL OR w.org_id = %s ORDER BY w.id""", (org_id, org_id)).fetchall()


# ---------- События ----------

def emit(conn, org_id: int, event_type: str, msg: dict | None, *, email: str = "", bounce: dict | None = None,
         occurred_at: datetime | None = None, extra: dict | None = None) -> None:
    """Положить событие в очередь всех вебхуков клиента, подписанных на этот тип.
    msg — строка messages (public_id, to_email, stream, tags, metadata) или None."""
    hooks = conn.execute("SELECT id FROM webhooks WHERE org_id = %s AND enabled AND %s = ANY (events)",
                         (org_id, event_type)).fetchall()
    if not hooks:
        return
    at = occurred_at or datetime.now(timezone.utc)
    event = {
        "id": "evt_" + secrets.token_hex(12), "type": event_type,
        "message_id": (msg or {}).get("public_id"), "email": email or (msg or {}).get("to_email") or "",
        "stream": (msg or {}).get("stream"), "tags": (msg or {}).get("tags") or [],
        "metadata": (msg or {}).get("metadata") or {}, "occurred_at": at.isoformat(),
    }
    if bounce:
        event["bounce"] = bounce
    if extra:
        event.update(extra)
    for h in hooks:
        conn.execute("INSERT INTO webhook_outbox (webhook_id, event) VALUES (%s, %s)", (h["id"], Jsonb(event)))


def sign(secret: str, body: bytes, ts: int | None = None) -> str:
    ts = ts or int(time.time())
    mac = hmac.new(secret.encode(), f"{ts}.".encode() + body, hashlib.sha256).hexdigest()
    return f"t={ts},v1={mac}"


def _post(url: str, secret: str, body: bytes) -> tuple[bool, str]:
    host = urllib.parse.urlparse(url).hostname or ""
    if not _public_host(host):
        return False, "адрес во внутренней сети или не резолвится"
    req = urllib.request.Request(url, data=body, method="POST", headers={
        "Content-Type": "application/json", "User-Agent": _UA, "X-Pochtar-Signature": sign(secret, body)})
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:  # noqa: S310 — адрес проверен выше
            return 200 <= resp.status < 300, f"HTTP {resp.status}"
    except urllib.error.HTTPError as exc:
        return False, f"HTTP {exc.code}"
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return False, str(getattr(exc, "reason", exc))[:200]


def deliver(webhook_id: int) -> dict:
    """Одна пачка для одного вебхука. Вызывается задачей воркера deliver_webhook."""
    with pool.connection() as conn:
        hook = conn.execute("SELECT id, org_id, url, secret_enc, enabled FROM webhooks WHERE id = %s",
                            (webhook_id,)).fetchone()
        if hook is None or not hook["enabled"]:
            return {"skipped": True}
        rows = conn.execute(
            "SELECT id, event, attempts FROM webhook_outbox WHERE webhook_id = %s AND status = 'pending' "
            "AND next_at <= NOW() ORDER BY id LIMIT %s", (webhook_id, BATCH)).fetchall()
    if not rows:
        return {"sent": 0}
    body = json.dumps({"events": [r["event"] for r in rows]}, ensure_ascii=False, separators=(",", ":")).encode()
    ok, info = _post(hook["url"], decrypt_secret(hook["secret_enc"]), body)
    ids = [r["id"] for r in rows]
    with pool.connection() as conn:
        if ok:
            conn.execute("UPDATE webhook_outbox SET status = 'delivered', delivered_at = NOW(), attempts = attempts + 1 "
                         "WHERE id = ANY (%s)", (ids,))
            conn.execute("UPDATE webhooks SET last_success_at = NOW(), last_error = '' WHERE id = %s", (webhook_id,))
            return {"sent": len(ids)}
        attempts = max(r["attempts"] for r in rows) + 1
        conn.execute("UPDATE webhooks SET last_error = %s WHERE id = %s", (info[:300], webhook_id))
        if attempts > len(RETRY_DELAYS):
            conn.execute("UPDATE webhook_outbox SET status = 'failed', attempts = attempts + 1, last_error = %s "
                         "WHERE id = ANY (%s)", (info[:300], ids))
            conn.execute("UPDATE webhooks SET enabled = FALSE, disabled_reason = %s WHERE id = %s",
                         (f"нет ответа 2xx больше суток: {info}"[:300], webhook_id))
            org = conn.execute("SELECT name FROM organizations WHERE id = %s", (hook["org_id"],)).fetchone()
            raise_alert("webhook_disabled", f"Вебхук {hook['url']} клиента {org['name'] if org else hook['org_id']} "
                        f"выключен: {info}", level="warning", dedupe_key=f"webhook:{webhook_id}")
        else:
            conn.execute(
                "UPDATE webhook_outbox SET attempts = attempts + 1, last_error = %s, "
                "next_at = NOW() + make_interval(secs => %s) WHERE id = ANY (%s)",
                (info[:300], RETRY_DELAYS[attempts - 1], ids))
    return {"sent": 0, "error": info}


def deliver_job(job: dict) -> dict:
    result = deliver(job["payload"]["webhook_id"])
    if result.get("sent") == BATCH:   # есть ещё — следующая пачка сразу
        from app.jobs import enqueue
        enqueue("deliver_webhook", {"webhook_id": job["payload"]["webhook_id"]}, priority=3)
    return result


def schedule_due() -> None:
    """Расписание воркера (10 с): по задаче на каждый вебхук с готовыми к отправке событиями."""
    from app.jobs import enqueue
    with pool.connection() as conn:
        rows = conn.execute(
            """SELECT DISTINCT x.webhook_id, w.org_id FROM webhook_outbox x JOIN webhooks w ON w.id = x.webhook_id
               WHERE x.status = 'pending' AND x.next_at <= NOW() AND w.enabled""").fetchall()
    for r in rows:
        enqueue("deliver_webhook", {"webhook_id": r["webhook_id"]}, org_id=r["org_id"], priority=3,
                dedupe_key=f"webhook:{r['webhook_id']}")


def send_test(webhook_id: int, org_id: int | None) -> dict:
    """Проверочное событие напрямую, без очереди: ответ клиента видно сразу."""
    with pool.connection() as conn:
        hook = conn.execute("SELECT url, secret_enc FROM webhooks WHERE id = %s AND (%s::bigint IS NULL OR org_id = %s)",
                            (webhook_id, org_id, org_id)).fetchone()
    if hook is None:
        raise DomainError("not_found", 404)
    event = {"id": "evt_test_" + secrets.token_hex(6), "type": "test", "message_id": None, "email": "test@example.com",
             "stream": "transactional", "tags": [], "metadata": {},
             "occurred_at": datetime.now(timezone.utc).isoformat()}
    body = json.dumps({"events": [event]}, separators=(",", ":")).encode()
    ok, info = _post(hook["url"], decrypt_secret(hook["secret_enc"]), body)
    return {"ok": ok, "response": info}
