"""Статистика по часам, тревоги о всплесках отказов и блоках, срок хранения данных."""
from datetime import datetime

from app.alerts import raise_alert, resolve_alert
from app.db import pool

FIELDS = ("accepted", "delivered", "deferred", "bounced", "failed", "complained", "unsubscribed", "suppressed",
          "opened", "clicked")

# Пороги тревог
BOUNCE_RATE = 0.08      # доля отказов за последний час
BOUNCE_MIN = 50         # от скольки писем считаем долю
COMPLAINT_RATE = 0.003  # 0,3% — порог Gmail
BLOCK_MIN = 10          # блоков с одного выхода к одному провайдеру за 15 минут


def bump(conn, org_id: int, stream: str, field: str, at: datetime | None = None, n: int = 1) -> None:
    if field not in FIELDS:
        raise ValueError(field)
    conn.execute(
        f"""INSERT INTO stats_hourly (hour, org_id, stream, {field})
            VALUES (date_trunc('hour', COALESCE(%s, NOW())), %s, %s, %s)
            ON CONFLICT (hour, org_id, stream) DO UPDATE SET {field} = stats_hourly.{field} + EXCLUDED.{field}""",
        (at, org_id, stream or "transactional", n),
    )


def series(org_id: int | None = None, days: int = 14, stream: str = "") -> dict:
    """По дням (days > 2) или по часам (days ≤ 2) + итоги + провайдеры получателей."""
    days = max(1, min(days, 90))
    unit = "hour" if days <= 2 else "day"
    sums = ", ".join(f"SUM({f})::int AS {f}" for f in FIELDS)
    params = {"org": org_id, "days": days, "stream": stream}
    where = ("hour > NOW() - make_interval(days => %(days)s) AND (%(org)s::bigint IS NULL OR org_id = %(org)s) "
             "AND (%(stream)s = '' OR stream = %(stream)s)")
    with pool.connection() as conn:
        rows = conn.execute(
            f"SELECT date_trunc('{unit}', hour) AS t, {sums} FROM stats_hourly WHERE {where} GROUP BY 1 ORDER BY 1",
            params).fetchall()
        total = conn.execute(f"SELECT {sums} FROM stats_hourly WHERE {where}", params).fetchone()
        providers = conn.execute(
            """SELECT to_domain AS domain, COUNT(*)::int AS total,
                      COUNT(*) FILTER (WHERE status = 'delivered')::int AS delivered,
                      COUNT(*) FILTER (WHERE status = 'bounced')::int AS bounced,
                      COUNT(*) FILTER (WHERE status IN ('queued', 'deferred'))::int AS pending
               FROM messages
               WHERE created_at > NOW() - make_interval(days => %(days)s)
                 AND (%(org)s::bigint IS NULL OR org_id = %(org)s) AND (%(stream)s = '' OR stream = %(stream)s)
               GROUP BY to_domain ORDER BY total DESC LIMIT 15""", params).fetchall()
        reasons = conn.execute(
            """SELECT bounce_class AS class, COUNT(*)::int AS count FROM messages
               WHERE status = 'bounced' AND created_at > NOW() - make_interval(days => %(days)s)
                 AND (%(org)s::bigint IS NULL OR org_id = %(org)s) AND (%(stream)s = '' OR stream = %(stream)s)
               GROUP BY 1 ORDER BY 2 DESC""", params).fetchall()
    total = {f: total[f] or 0 for f in FIELDS}
    done = total["delivered"] + total["bounced"]
    rates = {
        "delivery": round(total["delivered"] / done, 4) if done else None,
        "bounce": round(total["bounced"] / done, 4) if done else None,
        "complaint": round(total["complained"] / total["delivered"], 5) if total["delivered"] else None,
    }
    return {"unit": unit, "points": rows, "total": total, "rates": rates, "providers": providers,
            "bounce_classes": reasons}


def check_spikes() -> None:
    """Расписание воркера (5 мин): всплеск отказов/жалоб у клиента, блоки на выходе."""
    with pool.connection() as conn:
        orgs = conn.execute(
            """SELECT s.org_id, o.name, SUM(delivered)::int AS delivered, SUM(bounced)::int AS bounced,
                      SUM(complained)::int AS complained
               FROM stats_hourly s JOIN organizations o ON o.id = s.org_id
               WHERE hour >= date_trunc('hour', NOW() - INTERVAL '1 hour') GROUP BY s.org_id, o.name""").fetchall()
        blocks = conn.execute(
            """SELECT e.egress, m.to_domain, COUNT(*)::int AS n, MAX(e.response) AS sample
               FROM message_events e JOIN messages m ON m.id = e.message_id
               WHERE e.type IN ('bounced', 'deferred') AND e.occurred_at > NOW() - INTERVAL '15 minutes'
                 AND e.details->>'class' IN ('block', 'spam') AND e.egress <> ''
               GROUP BY e.egress, m.to_domain HAVING COUNT(*) >= %s""", (BLOCK_MIN,)).fetchall()
    for o in orgs:
        done = o["delivered"] + o["bounced"]
        key = f"bounce_spike:{o['org_id']}"
        if done >= BOUNCE_MIN and o["bounced"] / done >= BOUNCE_RATE:
            raise_alert("bounce_spike", f"У клиента {o['name']} {o['bounced']} отказов из {done} за час "
                        f"({o['bounced'] / done:.0%}). Проверьте базу адресов.", level="warning", dedupe_key=key)
        elif done >= BOUNCE_MIN:
            resolve_alert(key)
        ckey = f"complaint_spike:{o['org_id']}"
        if o["delivered"] >= 200 and o["complained"] / o["delivered"] >= COMPLAINT_RATE:
            raise_alert("complaint_spike", f"У клиента {o['name']} {o['complained']} жалоб на спам за час "
                        f"из {o['delivered']} доставленных.", level="critical", dedupe_key=ckey)
    for b in blocks:
        raise_alert("ip_blocked", f"Выход {b['egress']}: {b['n']} блокировок от {b['to_domain']} за 15 минут. "
                    f"Пример ответа: {(b['sample'] or '')[:200]}", level="critical",
                    dedupe_key=f"ip_blocked:{b['egress']}:{b['to_domain']}")


def purge_old() -> None:
    """Сроки хранения: тела писем — 30 дней, журнал и события — 180, подавления — бессрочно."""
    with pool.connection() as conn:
        conn.execute("DELETE FROM message_bodies WHERE created_at < NOW() - INTERVAL '30 days'")
        conn.execute("DELETE FROM messages WHERE created_at < NOW() - INTERVAL '180 days'")
        conn.execute("DELETE FROM webhook_outbox WHERE status <> 'pending' AND created_at < NOW() - INTERVAL '14 days'")
        conn.execute("DELETE FROM stats_hourly WHERE hour < NOW() - INTERVAL '400 days'")
        conn.execute("UPDATE alerts SET resolved_at = NOW() WHERE resolved_at IS NULL "
                     "AND created_at < NOW() - INTERVAL '7 days' AND kind IN ('bounce_spike', 'ip_blocked', 'test')")
