"""Отложенная отправка и «лучшее время».

send_at: время ISO 8601 (до 7 суток вперёд) или "optimal".
"optimal": час, в который получатель чаще всего открывал или нажимал ссылки в письмах этого клиента
(за 90 дней, без автоматических открытий). Нет истории получателя — лучший час по всем получателям
клиента (нужно от 20 открытий за 30 дней). Нет и её — отправляем сразу. Ждём не дольше суток.
"""
import logging
from datetime import datetime, timedelta, timezone

from app.db import pool
from app.errors import DomainError

log = logging.getLogger("app.scheduling")
MAX_AHEAD = timedelta(days=7)
NOW_SLACK = timedelta(seconds=60)


def parse_send_at(value) -> str | datetime | None:
    if value is None or str(value).strip() == "":
        return None
    value = str(value).strip()
    if value.lower() == "optimal":
        return "optimal"
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise DomainError("bad_send_at", 422) from None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    now = datetime.now(timezone.utc)
    if dt - now > MAX_AHEAD:
        raise DomainError("bad_send_at", 422)
    return dt if dt - now > NOW_SLACK else None


def _next_at_hour(hour: int, now: datetime) -> datetime | None:
    if now.hour == hour:
        return None
    at = now.replace(hour=hour, minute=0, second=0, microsecond=0)
    if at <= now:
        at += timedelta(days=1)
    return at


def optimal_times(conn, org_id: int, emails: list[str]) -> dict[str, datetime | None]:
    """email (в нижнем регистре) → когда отправить (None — сразу)."""
    now = datetime.now(timezone.utc)
    lowered = sorted({e.strip().lower() for e in emails})
    rows = conn.execute(
        """SELECT DISTINCT ON (email) email, h FROM (
               SELECT lower(m.to_email) AS email, EXTRACT(hour FROM e.occurred_at AT TIME ZONE 'UTC')::int AS h,
                      COUNT(*) AS n, MAX(e.occurred_at) AS last
               FROM messages m JOIN message_events e ON e.message_id = m.id
               WHERE m.org_id = %s AND lower(m.to_email) = ANY (%s)
                 AND e.type IN ('opened', 'clicked') AND COALESCE((e.details->>'auto')::boolean, false) = false
                 AND e.occurred_at > NOW() - INTERVAL '90 days'
               GROUP BY 1, 2) x
           ORDER BY email, n DESC, last DESC""", (org_id, lowered)).fetchall()
    personal = {r["email"]: r["h"] for r in rows}
    fallback = None
    if len(personal) < len(lowered):
        row = conn.execute(
            """SELECT EXTRACT(hour FROM occurred_at AT TIME ZONE 'UTC')::int AS h, COUNT(*) AS n
               FROM message_events
               WHERE org_id = %s AND type IN ('opened', 'clicked') AND occurred_at > NOW() - INTERVAL '30 days'
                 AND COALESCE((details->>'auto')::boolean, false) = false
               GROUP BY 1 ORDER BY 2 DESC LIMIT 1""", (org_id,)).fetchone()
        total = conn.execute(
            """SELECT COUNT(*)::int AS n FROM message_events WHERE org_id = %s AND type IN ('opened', 'clicked')
               AND occurred_at > NOW() - INTERVAL '30 days'""", (org_id,)).fetchone()["n"]
        if row and total >= 20:
            fallback = row["h"]
    out = {}
    for email in lowered:
        hour = personal.get(email, fallback)
        out[email] = None if hour is None else _next_at_hour(hour, now)
    return out


def best_hours(org_id: int) -> list[dict]:
    """Для кабинета: когда получатели клиента открывают письма (UTC, 30 дней)."""
    with pool.connection() as conn:
        return conn.execute(
            """SELECT EXTRACT(hour FROM occurred_at AT TIME ZONE 'UTC')::int AS hour, COUNT(*)::int AS n
               FROM message_events
               WHERE org_id = %s AND type IN ('opened', 'clicked') AND occurred_at > NOW() - INTERVAL '30 days'
                 AND COALESCE((details->>'auto')::boolean, false) = false
               GROUP BY 1 ORDER BY 1""", (org_id,)).fetchall()


def release_due() -> int:
    """Расписание воркера (каждые 30 с): пришло время — в очередь на передачу в MTA."""
    from app import sending  # noqa: PLC0415
    from app.jobs import enqueue  # noqa: PLC0415
    with pool.connection() as conn, conn.transaction():
        rows = conn.execute(
            """UPDATE messages SET status = 'queued', updated_at = NOW()
               WHERE id IN (SELECT id FROM messages WHERE status = 'scheduled' AND send_at <= NOW()
                            ORDER BY send_at LIMIT 2000 FOR UPDATE SKIP LOCKED)
               RETURNING id, org_id, (SELECT status FROM organizations o WHERE o.id = messages.org_id) AS org_status""",
        ).fetchall()
    for r in rows:
        if r["org_status"] not in ("active", "review"):
            sending.mark_failed(r["id"], r["org_id"], "Отправка клиента приостановлена")
            continue
        enqueue("inject_message", {"message_id": r["id"]}, org_id=r["org_id"], priority=2,
                dedupe_key=f"inject:{r['id']}")
    if rows:
        log.info("отложенные письма: %s в очередь", len(rows))
    return len(rows)
