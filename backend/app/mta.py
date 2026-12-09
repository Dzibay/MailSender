"""Связь с почтовыми узлами KumoMTA: проверка SMTP-логина, DKIM-ключи, настройки IP, приём событий.

Все вызовы идут от узлов с заголовком Authorization: Bearer <MTA_SECRET> (см. api/mta.py).
"""
import json
import logging
from datetime import datetime, timezone

from psycopg.types.json import Jsonb

from app import credentials, domains
from app.db import pool

log = logging.getLogger("app.mta")

# Тип записи журнала KumoMTA → наш тип события и статус письма
EVENT_TYPES = {
    "Reception": ("received", None),
    "Delivery": ("delivered", "delivered"),
    "TransientFailure": ("deferred", "deferred"),
    "Bounce": ("bounced", "bounced"),
    "Expiration": ("failed", "failed"),
    "AdminBounce": ("failed", "failed"),
}
# Итоговые статусы не перезаписываются промежуточными (события могут прийти не по порядку)
FINAL = ("delivered", "bounced", "failed")


def smtp_auth(username: str, password: str, ip: str) -> dict:
    cred = credentials.verify_smtp(username, password, ip)
    if cred is None:
        return {"ok": False}
    allowed = domains.verified_domains(cred["org_id"])
    if cred["allowed_domains"]:
        allowed = [d for d in allowed if d in cred["allowed_domains"]]
    return {"ok": True, "org_id": cred["org_id"], "stream": cred["stream"],
            "credential_id": cred["credential_id"], "domains": allowed}


def dkim(domain: str) -> dict:
    info = domains.signing_info(domain)
    return {"ok": True, **info} if info else {"ok": False}


def node_config(node: str, version: str = "") -> dict:
    """Пулы и IP узла. KumoMTA перечитывает это раз в минуту (kumo.memoize)."""
    with pool.connection() as conn:
        conn.execute("UPDATE mta_nodes SET last_seen_at = NOW(), version = COALESCE(NULLIF(%s, ''), version) "
                     "WHERE name = %s", (version[:100], node))
        rows = conn.execute(
            """SELECT a.ip, a.ptr_name, a.weight, a.status, p.name AS pool
               FROM ip_addresses a JOIN mta_nodes n ON n.id = a.node_id
               LEFT JOIN ip_pools p ON p.id = a.pool_id
               WHERE n.name = %s AND a.status IN ('warmup', 'active') AND p.name IS NOT NULL
               ORDER BY a.id""",
            (node,),
        ).fetchall()
    sources, pools = {}, {}
    for r in rows:
        name = "ip-" + r["ip"].replace(".", "-").replace(":", "-")
        sources[name] = {"source_address": r["ip"], "ehlo_domain": r["ptr_name"]}
        pools.setdefault(r["pool"], []).append({"name": name, "weight": max(r["weight"], 1)})
    return {"sources": sources, "pools": pools}


def _ts(record: dict) -> datetime:
    """event_time — ISO с наносекундами (точнее), timestamp — целые секунды."""
    raw = record.get("event_time")
    if isinstance(raw, str) and len(raw) >= 19:
        sec, _, frac = raw.rstrip("Z").partition(".")
        try:
            return datetime.fromisoformat(f"{sec}.{(frac + '000000')[:6]}+00:00")
        except ValueError:
            pass
    ts = record.get("timestamp")
    return datetime.fromtimestamp(ts, timezone.utc) if isinstance(ts, (int, float)) else datetime.now(timezone.utc)


def _header(record: dict, name: str) -> str:
    for key, value in (record.get("headers") or {}).items():
        if key.lower() == name.lower():
            return value if isinstance(value, str) else str(value)
    return ""


def _response_text(record: dict) -> tuple[str, int | None]:
    resp = record.get("response") or {}
    code = resp.get("code")
    enhanced = resp.get("enhanced_code") or {}
    enh = ""
    if isinstance(enhanced, dict) and enhanced.get("class"):
        enh = f"{enhanced.get('class')}.{enhanced.get('subject')}.{enhanced.get('detail')} "
    text = f"{code or ''} {enh}{resp.get('content') or ''}".strip()
    return text[:1000], code if isinstance(code, int) else None


def _create_smtp_message(conn, record: dict, public_id: str) -> dict | None:
    """Письмо пришло по SMTP — в журнале его ещё нет, заводим по записи Reception."""
    meta = record.get("meta") or {}
    try:
        org_id = int(meta.get("pch_org"))
    except (TypeError, ValueError):
        return None
    from_raw = _header(record, "From")
    from_email = from_raw.rsplit("<", 1)[-1].rstrip(">").strip() if from_raw else ""
    recipient = record.get("recipient") or ""
    try:
        tags = [t.strip()[:64] for t in str(meta.get("pch_tags") or "").split(",") if t.strip()][:10]
        metadata = json.loads(meta.get("pch_metadata") or "{}")
        if not isinstance(metadata, dict):
            metadata = {}
    except ValueError:
        metadata = {}
    cred = meta.get("pch_cred")
    return conn.execute(
        """INSERT INTO messages (public_id, org_id, stream, source, smtp_credential_id, from_email, from_domain,
                  to_email, to_domain, subject, tags, metadata, mta_id, size_bytes, injected_at)
           VALUES (%s, %s, %s, 'smtp', %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, NOW())
           ON CONFLICT (public_id) DO NOTHING RETURNING id, org_id, status""",
        (public_id, org_id, meta.get("pch_stream") or "transactional", int(cred) if str(cred).isdigit() else None,
         from_email, from_email.rsplit("@", 1)[-1].lower(), recipient, recipient.rsplit("@", 1)[-1].lower(),
         _header(record, "Subject")[:500], tags, Jsonb(metadata), record.get("id") or "", record.get("size") or 0),
    ).fetchone()


def ingest_events(records: list[dict]) -> dict:
    """Пачка записей журнала от KumoMTA. Идемпотентно по смыслу: повтор пачки даст дубль событий,
    но статус письма от этого не испортится (итоговые статусы не перезаписываются)."""
    stored = skipped = 0
    with pool.connection() as conn:
        for record in records:
            kind = record.get("type")
            if kind not in EVENT_TYPES:
                skipped += 1
                continue
            event_type, new_status = EVENT_TYPES[kind]
            public_id = _header(record, "X-Pochtar-Id") or (record.get("meta") or {}).get("pch_id") or ""
            mta_id = record.get("id") or ""
            msg = None
            if public_id:
                msg = conn.execute("SELECT id, org_id, status FROM messages WHERE public_id = %s", (public_id,)).fetchone()
            if msg is None and mta_id:
                msg = conn.execute("SELECT id, org_id, status FROM messages WHERE mta_id = %s", (mta_id,)).fetchone()
            if msg is None and kind == "Reception" and public_id:
                msg = _create_smtp_message(conn, record, public_id)
            if msg is None:
                skipped += 1
                continue

            response, code = _response_text(record)
            egress = record.get("egress_source") or ""
            peer = ((record.get("peer_address") or {}).get("name") or "")[:255]
            at = _ts(record)
            details = {k: record.get(k) for k in ("bounce_classification", "num_attempts", "site", "egress_pool")
                       if record.get(k) not in (None, "", "Uncategorized")}
            conn.execute(
                """INSERT INTO message_events (message_id, org_id, type, response, smtp_code, egress, peer, details,
                          occurred_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                (msg["id"], msg["org_id"], event_type, response if kind != "Reception" else "", code, egress, peer,
                 Jsonb(details), at),
            )
            conn.execute(
                """UPDATE messages SET
                       mta_id = CASE WHEN mta_id = '' THEN %(mta_id)s ELSE mta_id END,
                       status = CASE WHEN %(status)s::text IS NULL OR status = ANY (%(final)s) THEN status
                                     ELSE %(status)s END,
                       last_response = CASE WHEN %(status)s::text IS NULL THEN last_response ELSE %(resp)s END,
                       egress = CASE WHEN %(egress)s <> '' THEN %(egress)s ELSE egress END,
                       attempts = GREATEST(attempts, %(attempts)s),
                       bounce_class = CASE WHEN %(kind)s = 'Bounce' THEN %(bclass)s ELSE bounce_class END,
                       updated_at = NOW()
                   WHERE id = %(id)s""",
                {"mta_id": mta_id, "status": new_status, "final": list(FINAL), "resp": response, "egress": egress,
                 # num_attempts в KumoMTA = попыток ДО этой; сама попытка — +1
                 "attempts": int(record.get("num_attempts") or 0)
                             + (1 if kind in ("Delivery", "TransientFailure", "Bounce") else 0), "kind": kind,
                 "bclass": str(record.get("bounce_classification") or ""), "id": msg["id"]},
            )
            stored += 1
    return {"stored": stored, "skipped": skipped}
