"""Связь с почтовыми узлами KumoMTA: проверка SMTP-логина, DKIM-ключи, настройки IP, приём событий.

Все вызовы идут от узлов с заголовком Authorization: Bearer <MTA_SECRET> (см. api/mta.py).
"""
import json
import logging
import re
from datetime import datetime, timezone

from psycopg.types.json import Jsonb

from app import bounces, credentials, domains, routing, stats, suppressions, webhooks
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
    "OOB": ("bounced", "bounced"),        # отказ пришёл позже отдельным письмом (DSN) на bounce-домен
    "Feedback": ("complained", None),     # жалоба на спам (ARF от Mail.ru / Яндекса / FBL)
}
# Итоговые статусы не перезаписываются промежуточными (события могут прийти не по порядку)
FINAL = ("delivered", "bounced", "failed")


def smtp_auth(username: str, password: str, ip: str, node: str = "") -> dict:
    cred = credentials.verify_smtp(username, password, ip)
    if cred is None:
        return {"ok": False}
    if node:
        # личный сервер клиента принимает по SMTP только его письма
        with pool.connection() as conn:
            owner = conn.execute("SELECT org_id FROM mta_nodes WHERE name = %s", (node,)).fetchone()
        if owner and owner["org_id"] is not None and owner["org_id"] != cred["org_id"]:
            return {"ok": False}
    allowed = domains.verified_domains(cred["org_id"])
    if cred["allowed_domains"]:
        allowed = [d for d in allowed if d in cred["allowed_domains"]]
    return {"ok": True, "org_id": cred["org_id"], "stream": cred["stream"],
            "credential_id": cred["credential_id"], "domains": allowed}


def admit(org_id: int, stream: str, content: str) -> dict:
    """Письмо по SMTP перед приёмом: статус клиента, лимит, баланс, для рассылки — preflight.
    ok=False → KumoMTA отклоняет письмо с этим текстом (клиент видит его в ответе SMTP)."""
    from app import billing, clients, preflight  # noqa: PLC0415
    texts = {"org_paused": "Account is paused, contact support",
             "daily_limit": "Daily sending limit reached",
             "no_balance": "Insufficient balance, top up your account"}
    try:
        if stream == "bulk":
            raw = content.encode("utf-8", "replace")
            parsed = preflight.parse_raw(raw)
            res = preflight.check(org_id, raw=raw, size=len(raw), **parsed)
            if not res["ok"]:
                worst = next((p for p in res["problems"] if p["fatal"]), (res["problems"] or [{"code": "score"}])[0])
                return {"ok": False, "code": 554, "text": f"5.7.1 Bulk message rejected by preflight check: {worst['code']}"
                        f" (score {res['score']}), see your dashboard"}
        with pool.connection() as conn, conn.transaction():
            clients.admit(conn, org_id, 1)
            billing.charge(conn, org_id, 1)
    except Exception as exc:   # noqa: BLE001 — DomainError с понятным кодом, иное пропускаем (не роняем приём)
        code = getattr(exc, "code", "")
        if code in texts:
            return {"ok": False, "code": 550 if code != "daily_limit" else 452,
                    "text": ("5.7.1 " if code != "daily_limit" else "4.5.3 ") + texts[code]}
        log.exception("admit org %s", org_id)
    return {"ok": True}


def dkim(domain: str) -> dict:
    info = domains.signing_info(domain)
    return {"ok": True, **info} if info else {"ok": False}


def node_config(node: str, version: str = "") -> dict:
    """Пулы, IP, внешние выходы, правила маршрутизации и потолки прогрева узла.
    KumoMTA перечитывает это раз в минуту (kumo.memoize) — изменения из админки применяются без перезапуска."""
    with pool.connection() as conn:
        me = conn.execute("UPDATE mta_nodes SET last_seen_at = NOW(), version = COALESCE(NULLIF(%s, ''), version) "
                          "WHERE name = %s RETURNING org_id", (version[:100], node)).fetchone()
        cfg = routing.build_node_config(conn, node)
        # клиенты с личными серверами: их письма по SMTP этот узел не отправляет сам, а передаёт в backend (relay)
        mine = me["org_id"] if me else None
        cfg["own_relay"] = {str(o): 1 for o in routing.own_servers(conn) if o != mine}
        return cfg


def _tags_meta(meta: dict) -> tuple[list[str], dict]:
    tags = [t.strip()[:64] for t in str(meta.get("pch_tags") or "").split(",") if t.strip()][:10]
    try:
        metadata = json.loads(meta.get("pch_metadata") or "{}")
    except ValueError:
        metadata = {}
    return tags, metadata if isinstance(metadata, dict) else {}


def relay(data: dict) -> dict:
    """Письмо клиента с личным сервером пришло по SMTP на общий узел. Узел его не отправляет, а передаёт сюда:
    заводим письмо в журнал и отдаём личному серверу, как письмо из API (повторы — задачей inject_message).
    Деньги и лимит уже учтены при приёме (admit)."""
    from email.parser import BytesHeaderParser  # noqa: PLC0415
    from email.policy import default as email_policy  # noqa: PLC0415
    from email.utils import parseaddr  # noqa: PLC0415

    import zlib  # noqa: PLC0415

    from app import sending  # noqa: PLC0415

    public_id, org_id = data["id"], int(data["org"])
    stream = data.get("stream") or "transactional"
    body = data["content"].encode("utf-8", "replace")
    head, sep, rest = body.partition(b"\r\n\r\n")
    head = re.sub(rb"(?im)^X-KumoRef:[^\r\n]*\r\n(?:[ \t][^\r\n]*\r\n)*", b"", head + b"\r\n")[:-2]
    body = head + sep + rest   # метку отказов общего узла убираем — личный сервер поставит свою
    raw = f"X-Pochtar-Org: {org_id}\r\nX-Pochtar-Stream: {stream}\r\n".encode() + body
    hdr = BytesHeaderParser(policy=email_policy).parsebytes(body)
    from_email = parseaddr(str(hdr.get("From") or ""))[1]
    to_email = data["recipient"]
    tags, metadata = _tags_meta(data)
    cred = str(data.get("cred") or "")
    with pool.connection() as conn, conn.transaction():
        row = conn.execute(
            """INSERT INTO messages (public_id, org_id, stream, source, smtp_credential_id, from_email, from_domain,
                      to_email, to_domain, subject, tags, metadata, size_bytes)
               VALUES (%s, %s, %s, 'smtp', %s, %s, %s, %s, %s, %s, %s, %s, %s)
               ON CONFLICT (public_id) DO NOTHING RETURNING id""",
            (public_id, org_id, stream, int(cred) if cred.isdigit() else None, from_email,
             from_email.rsplit("@", 1)[-1].lower(), to_email, to_email.rsplit("@", 1)[-1].lower(),
             str(hdr.get("Subject") or "")[:500], tags, Jsonb(metadata), len(raw))).fetchone()
        if row:
            stats.bump(conn, org_id, stream, "accepted")
        else:
            # запись Reception с общего узла успела завести письмо раньше — оно ещё не передано личному серверу
            # (mta_node пуст), значит отметка «передано» от той записи не настоящая
            row = conn.execute("""UPDATE messages SET injected_at = NULL WHERE public_id = %s AND mta_node = ''
                                  RETURNING id""", (public_id,)).fetchone() \
                or conn.execute("SELECT id FROM messages WHERE public_id = %s", (public_id,)).fetchone()
        conn.execute("INSERT INTO message_bodies (message_id, raw) VALUES (%s, %s) ON CONFLICT (message_id) DO NOTHING",
                     (row["id"], zlib.compress(raw)))
    if not sending.inject(row["id"]):
        sending.queue_inject(row["id"], org_id)
    return {"ok": True}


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
    tags, metadata = _tags_meta(meta)
    cred = meta.get("pch_cred")
    stream = meta.get("pch_stream") or "transactional"
    msg = conn.execute(
        f"""INSERT INTO messages (public_id, org_id, stream, source, smtp_credential_id, from_email, from_domain,
                  to_email, to_domain, subject, tags, metadata, mta_id, size_bytes, injected_at)
           VALUES (%s, %s, %s, 'smtp', %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                   CASE WHEN %s THEN NULL ELSE NOW() END)
           ON CONFLICT (public_id) DO NOTHING RETURNING {_MSG_COLS}""",
        (public_id, org_id, stream, int(cred) if str(cred).isdigit() else None,
         from_email, from_email.rsplit("@", 1)[-1].lower(), recipient, recipient.rsplit("@", 1)[-1].lower(),
         _header(record, "Subject")[:500], tags, Jsonb(metadata), record.get("id") or "", record.get("size") or 0,
         bool(meta.get("pch_relay"))),   # письмо для личного сервера: передаст его relay(), а не этот узел
    ).fetchone()
    if msg:
        stats.bump(conn, org_id, stream, "accepted", _ts(record))
    return msg


_MSG_COLS = "id, public_id, org_id, status, stream, to_email, tags, metadata"
_PUBLIC_ID_RE = re.compile(r"msg_[0-9a-f]{16,40}")


def _find_async(conn, record: dict) -> dict | None:
    """OOB-отказ или жалоба (ARF) пришли отдельным письмом: ищем исходное по X-Pochtar-Id внутри,
    иначе — по адресу получателя (последнее письмо за 30 дней)."""
    for public_id in dict.fromkeys(_PUBLIC_ID_RE.findall(json.dumps(record, ensure_ascii=False))):
        msg = conn.execute(f"SELECT {_MSG_COLS} FROM messages WHERE public_id = %s", (public_id,)).fetchone()
        if msg:
            return msg
    arf = ((record.get("feedback_report") or {}).get("arf") or {})
    rcpts = arf.get("original_rcpt_to") or []
    email = (rcpts[0] if isinstance(rcpts, list) and rcpts else rcpts) or record.get("recipient") or ""
    if not isinstance(email, str) or "@" not in email:
        return None
    return conn.execute(
        f"""SELECT {_MSG_COLS} FROM messages WHERE lower(to_email) = lower(%s)
            AND created_at > NOW() - INTERVAL '30 days' ORDER BY id DESC LIMIT 1""",
        (email.strip("<> "),)).fetchone()


def _after_event(conn, msg: dict, kind: str, response: str, code: int | None, details: dict, at: datetime) -> None:
    """Последствия события: подавление адреса, статистика, вебхуки. Только при смене статуса."""
    prev = msg["status"]
    org_id, stream = msg["org_id"], msg["stream"]
    if kind == "Delivery" and prev not in FINAL:
        stats.bump(conn, org_id, stream, "delivered", at)
        webhooks.emit(conn, org_id, "delivered", msg, occurred_at=at)
    elif kind in ("Bounce", "OOB") and (prev not in FINAL or (kind == "OOB" and prev == "delivered")):
        cls = details.get("class", "hard")
        if prev == "delivered":
            stats.bump(conn, org_id, stream, "delivered", at, -1)
        stats.bump(conn, org_id, stream, "bounced", at)
        webhooks.emit(conn, org_id, "bounced", msg, occurred_at=at,
                      bounce={"class": cls, "reason": details.get("bounce_classification", ""), "smtp_code": code,
                              "response": response})
        if cls in bounces.PERMANENT_SUPPRESS and suppressions.add(
                conn, org_id, msg["to_email"], "all", "hard_bounce", response[:300], msg["id"]):
            webhooks.emit(conn, org_id, "suppressed", msg, occurred_at=at)
    elif kind == "TransientFailure" and prev not in FINAL:
        stats.bump(conn, org_id, stream, "deferred", at)
        webhooks.emit(conn, org_id, "deferred", msg, occurred_at=at,
                      bounce={"class": details.get("class", "soft"), "reason": "", "smtp_code": code,
                              "response": response})
    elif kind in ("Expiration", "AdminBounce") and prev not in FINAL:
        stats.bump(conn, org_id, stream, "failed", at)
        webhooks.emit(conn, org_id, "failed", msg, occurred_at=at)
    elif kind == "Feedback":
        if suppressions.add(conn, org_id, msg["to_email"], "bulk", "complaint", "жалоба на спам (FBL)", msg["id"]):
            stats.bump(conn, org_id, stream, "complained", at)
            webhooks.emit(conn, org_id, "complained", msg, occurred_at=at)


def ingest_events(records: list[dict]) -> dict:
    """Пачка записей журнала от KumoMTA. Повтор пачки даст дубль строк в журнале событий,
    но статус, статистика и вебхуки срабатывают только при смене статуса."""
    stored = skipped = 0
    with pool.connection() as conn:
        for record in records:
            kind = record.get("type")
            if kind not in EVENT_TYPES:
                skipped += 1
                continue
            event_type, new_status = EVENT_TYPES[kind]
            if (record.get("meta") or {}).get("pch_relay") and kind in ("Delivery", "TransientFailure"):
                skipped += 1   # это передача письма личному серверу, а не доставка получателю
                continue
            public_id = _header(record, "X-Pochtar-Id") or (record.get("meta") or {}).get("pch_id") or ""
            mta_id = record.get("id") or ""
            msg = None
            if kind in ("OOB", "Feedback"):
                msg = _find_async(conn, record)
                mta_id = ""
            else:
                if public_id:
                    msg = conn.execute(f"SELECT {_MSG_COLS} FROM messages WHERE public_id = %s",
                                       (public_id,)).fetchone()
                if msg is None and mta_id:
                    msg = conn.execute(f"SELECT {_MSG_COLS} FROM messages WHERE mta_id = %s", (mta_id,)).fetchone()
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
            if kind in ("Bounce", "OOB", "TransientFailure"):
                details["class"] = bounces.classify(code, response, str(record.get("bounce_classification") or ""))
            if kind == "Feedback":
                arf = (record.get("feedback_report") or {}).get("arf") or {}
                details["feedback_type"] = arf.get("feedback_type") or "abuse"
                details["user_agent"] = str(arf.get("user_agent") or "")[:100]
            conn.execute(
                """INSERT INTO message_events (message_id, org_id, type, response, smtp_code, egress, peer, details,
                          occurred_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                (msg["id"], msg["org_id"], event_type, response if kind not in ("Reception", "Feedback") else "", code,
                 egress, peer, Jsonb(details), at),
            )
            _after_event(conn, msg, kind, response, code, details, at)
            conn.execute(
                """UPDATE messages SET
                       mta_id = CASE WHEN mta_id = '' THEN %(mta_id)s ELSE mta_id END,
                       status = CASE WHEN %(status)s::text IS NULL THEN status
                                     WHEN %(kind)s = 'OOB' AND status <> 'bounced' THEN 'bounced'
                                     WHEN status = ANY (%(final)s) THEN status
                                     ELSE %(status)s END,
                       last_response = CASE WHEN %(status)s::text IS NULL THEN last_response ELSE %(resp)s END,
                       egress = CASE WHEN %(egress)s <> '' THEN %(egress)s ELSE egress END,
                       attempts = GREATEST(attempts, %(attempts)s),
                       bounce_class = CASE WHEN %(kind)s IN ('Bounce', 'OOB') THEN %(bclass)s ELSE bounce_class END,
                       updated_at = NOW()
                   WHERE id = %(id)s""",
                {"mta_id": mta_id, "status": new_status, "final": list(FINAL), "resp": response, "egress": egress,
                 # num_attempts в KumoMTA = попыток ДО этой; сама попытка — +1
                 "attempts": int(record.get("num_attempts") or 0)
                             + (1 if kind in ("Delivery", "TransientFailure", "Bounce") else 0), "kind": kind,
                 "bclass": details.get("class", ""), "id": msg["id"]},
            )
            stored += 1
    return {"stored": stored, "skipped": skipped}


def is_suppressed(org_id: int, stream: str, email: str) -> bool:
    """Для Lua-хука RCPT TO при приёме по SMTP."""
    with pool.connection() as conn:
        return bool(suppressions.suppressed_set(conn, org_id, [email], stream))
