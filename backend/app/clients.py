"""Клиенты: оценка (0–100), уровень доверия, автопауза по порогам, рост лимита по истории, правка из админки,
допуск письма (статус, суточный лимит, баланс) — общий для HTTP API и SMTP.

Уровни доверия (куда уходят письма):
  start   — стартовые пулы (start-transactional / start-bulk): новые и сомнительные, чтобы не портили основные IP;
  trusted — основные пулы потоков (transactional / bulk);
  личный сервер клиента — выше обоих, если настроен.
Куда попадает новый клиент — настройка new_client_trust; админ переводит клиентов перетаскиванием на доске.
Режим trust_mode: auto — уровень меняет рейтинг (update_trust, если trust_auto = 1), manual — закреплён админом.

Оценка за сутки по письмам клиента:
  жёсткие отказы (адреса нет, домена нет, прочие 5xx) — плохая база адресов;
  несуществующие адреса — отдельно (купленная или старая база);
  жалобы на спам;
  отказы «спам по содержимому».
Блоки по репутации IP (block) клиенту не засчитываем — это наша зона.
"""
import logging

from psycopg.types.json import Jsonb

from app import audit
from app.alerts import raise_alert, resolve_alert
from app.db import pool
from app.errors import DomainError
from app.settings_store import get_setting

log = logging.getLogger("app.clients")
STATUSES = ("review", "active", "paused", "blocked")
TRUST_LEVELS = ("start", "trusted")
TRUST_MODES = ("auto", "manual")
HARD = ("no_mailbox", "bad_domain", "hard")
INVALID = ("no_mailbox", "bad_domain")


def _num(key: str, default: float) -> float:
    try:
        return float(get_setting(key, str(default)) or default)
    except ValueError:
        return default


# ---------- Допуск письма ----------

def effective_limit(org: dict) -> int:
    """0 — без лимита. На проверке — не больше review_daily_limit."""
    limit = int(org["daily_limit"] or 0)
    if org["status"] == "review":
        review = int(_num("review_daily_limit", 100))
        limit = min(limit, review) if limit else review
    return limit


def admit(conn, org_id: int, count: int) -> None:
    """Можно ли принять count писем сейчас. Вызывается в транзакции отправки, до вставки писем."""
    org = conn.execute("SELECT status, daily_limit FROM organizations WHERE id = %s", (org_id,)).fetchone()
    if org is None or org["status"] not in ("active", "review"):
        raise DomainError("org_paused", 403)
    limit = effective_limit(org)
    if limit:
        sent = conn.execute(
            "SELECT COUNT(*)::int AS n FROM messages WHERE org_id = %s AND created_at > NOW() - INTERVAL '1 day'",
            (org_id,)).fetchone()["n"]
        if sent + count > limit:
            raise DomainError("daily_limit", 429)


# ---------- Оценка и автопауза ----------

def _metrics(conn, hours: int = 24) -> list[dict]:
    return conn.execute(
        """SELECT o.id, o.name, o.status, o.trust, o.trust_mode,
                  COUNT(m.id) FILTER (WHERE m.source <> 'test')::int AS sent,
                  COUNT(m.id) FILTER (WHERE m.status = 'delivered')::int AS delivered,
                  COUNT(m.id) FILTER (WHERE m.status = 'bounced' AND m.bounce_class = ANY (%(hard)s))::int AS hard,
                  COUNT(m.id) FILTER (WHERE m.status = 'bounced' AND m.bounce_class = ANY (%(invalid)s))::int AS invalid,
                  COUNT(m.id) FILTER (WHERE m.status = 'bounced' AND m.bounce_class = 'spam')::int AS spam,
                  (SELECT COUNT(*)::int FROM message_events e WHERE e.org_id = o.id AND e.type = 'complained'
                     AND e.occurred_at > NOW() - make_interval(hours => %(h)s)) AS complaints
           FROM organizations o
           LEFT JOIN messages m ON m.org_id = o.id AND m.created_at > NOW() - make_interval(hours => %(h)s)
           GROUP BY o.id""",
        {"hard": list(HARD), "invalid": list(INVALID), "h": hours}).fetchall()


def score_of(m: dict) -> tuple[int | None, dict]:
    sent = m["sent"]
    details = {k: m[k] for k in ("sent", "delivered", "hard", "invalid", "spam", "complaints")}
    if sent < 20:
        return None, details
    pct = lambda n: round(n * 100 / sent, 2)  # noqa: E731
    details.update(hard_pct=pct(m["hard"]), invalid_pct=pct(m["invalid"]), spam_pct=pct(m["spam"]),
                   complaint_pct=pct(m["complaints"]))
    # штрафы: 1% жёстких отказов = 6 баллов, 1% несуществующих = ещё 4, 0.1% жалоб = 10, 1% «спам» = 5
    penalty = details["hard_pct"] * 6 + details["invalid_pct"] * 4 + details["complaint_pct"] * 100 \
        + details["spam_pct"] * 5
    return max(0, min(100, round(100 - penalty))), details


def score_all() -> list[dict]:
    """Расписание воркера (каждые 10 минут): оценка всех, автопауза по порогам.
    Не останавливаем только закреплённых админом доверенных (свои бренды) — по ним тревога."""
    bounce_max = _num("autopause_org_bounce_pct", 5)
    complaint_max = _num("autopause_org_complaint_pct", 0.3)
    min_sent = _num("autopause_org_min_sent", 200)
    paused = []
    with pool.connection() as conn:
        rows = _metrics(conn)
        for m in rows:
            score, details = score_of(m)
            conn.execute("UPDATE organizations SET score = %s, score_details = %s, score_at = NOW() WHERE id = %s",
                         (score, Jsonb(details), m["id"]))
    for m in rows:
        if m["sent"] < min_sent or m["status"] not in ("active", "review"):
            continue
        hard_pct = m["hard"] * 100 / m["sent"]
        compl_pct = m["complaints"] * 100 / m["sent"]
        reasons = []
        if hard_pct >= bounce_max:
            reasons.append(f"жёстких отказов {hard_pct:.1f}% (порог {bounce_max:g}%)")
        if compl_pct >= complaint_max:
            reasons.append(f"жалоб {compl_pct:.2f}% (порог {complaint_max:g}%)")
        if not reasons:
            resolve_alert(f"org_bad:{m['id']}")
            continue
        text = f"Клиент «{m['name']}» (#{m['id']}): за сутки {m['sent']} писем, " + ", ".join(reasons)
        if not (m["trust_mode"] == "manual" and m["trust"] == "trusted"):
            with pool.connection() as conn:
                # автопауза заодно возвращает клиента в стартовый пул (если уровень по рейтингу)
                done = conn.execute(
                    """UPDATE organizations SET status = 'paused', paused_reason = %s,
                              trust_at = CASE WHEN trust_mode = 'auto' AND trust <> 'start' THEN NOW() ELSE trust_at END,
                              trust = CASE WHEN trust_mode = 'auto' THEN 'start' ELSE trust END
                       WHERE id = %s AND status IN ('active', 'review')""",
                    ("Автопауза: " + "; ".join(reasons), m["id"])).rowcount
            if done:
                audit.log_action("org.autopause", f"org:{m['id']}", {"reasons": reasons}, actor="system")
                raise_alert("org_autopause", text + ". Отправка остановлена, проверьте базу адресов клиента.",
                            level="critical", dedupe_key=f"org_autopause:{m['id']}")
                paused.append({"org_id": m["id"], "reasons": reasons})
        else:
            # свой бренд не останавливаем сами — только тревога
            raise_alert("org_bad", text + ". Клиент закреплён доверенным — автопаузы нет, проверьте рассылку.",
                        level="critical", dedupe_key=f"org_bad:{m['id']}")
    return paused


def update_trust() -> list[dict]:
    """Расписание воркера (раз в час): перевод между стартовым пулом и доверенными по рейтингу.

    Повышение (start → trusted): клиент активен, с регистрации и с последнего перевода прошло
    не меньше trust_min_days дней,
    за 30 дней доставлено не меньше trust_min_delivered писем и оценка за 30 дней не ниже trust_min_score.
    Понижение (trusted → start): за 7 дней от trust_drop_min_sent писем и оценка ниже trust_drop_score.
    Закреплённый админом уровень (trust_mode manual) рейтинг не трогает; trust_auto = 0 — автоперевод выключен.
    """
    if get_setting("trust_auto", "1").strip() == "0":
        return []
    min_days = _num("trust_min_days", 14)
    min_delivered = _num("trust_min_delivered", 2000)
    min_score = _num("trust_min_score", 90)
    drop_score = _num("trust_drop_score", 70)
    drop_min_sent = _num("trust_drop_min_sent", 100)
    changes = []
    with pool.connection() as conn:
        autos = {r["id"]: r for r in conn.execute(
            """SELECT id, name, status, trust,
                      GREATEST(created_at, COALESCE(trust_at, created_at)) < NOW() - make_interval(days => %s)
                          AS old_enough
               FROM organizations WHERE trust_mode = 'auto'""", (int(min_days),)).fetchall()}
        if not autos:
            return changes
        month = {m["id"]: m for m in _metrics(conn, 24 * 30)}
        week = {m["id"]: m for m in _metrics(conn, 24 * 7)}
        for oid, o in autos.items():
            if o["trust"] == "start":
                m = month.get(oid)
                if not m or o["status"] != "active" or not o["old_enough"] or m["delivered"] < min_delivered:
                    continue
                score, _ = score_of(m)
                if score is None or score < min_score:
                    continue
                new, why = "trusted", f"оценка за 30 дней {score}, доставлено {m['delivered']}"
            else:
                m = week.get(oid)
                if not m or m["sent"] < drop_min_sent:
                    continue
                score, _ = score_of(m)
                if score is None or score >= drop_score:
                    continue
                new, why = "start", f"оценка за 7 дней {score} (порог {drop_score:g}), писем {m['sent']}"
            conn.execute("""UPDATE organizations SET trust = %s, trust_at = NOW()
                            WHERE id = %s AND trust_mode = 'auto'""", (new, oid))
            changes.append({"org_id": oid, "name": o["name"], "from": o["trust"], "to": new, "why": why})
    for c in changes:
        audit.log_action("org.trust", f"org:{c['org_id']}", c, actor="system")
        if c["to"] == "start":
            raise_alert("org_trust_drop",
                        f"Клиент «{c['name']}» (#{c['org_id']}) переведён в стартовый пул: {c['why']}.",
                        dedupe_key=f"org_trust_drop:{c['org_id']}")
        else:
            resolve_alert(f"org_trust_drop:{c['org_id']}")
    if changes:
        log.info("уровень доверия изменён: %s", [(c["org_id"], c["to"]) for c in changes])
    return changes


def grow_limits() -> list[dict]:
    """Раз в сутки: хорошим клиентам с лимитом, которые упираются в него, поднимаем лимит."""
    good = _num("client_good_score", 90)
    growth = _num("client_limit_growth_pct", 50) / 100
    cap = int(_num("client_limit_max", 200000))
    grown = []
    with pool.connection() as conn:
        rows = conn.execute(
            """SELECT o.id, o.name, o.daily_limit, o.score,
                      (SELECT COUNT(*)::int FROM messages m WHERE m.org_id = o.id
                         AND m.created_at > NOW() - INTERVAL '1 day') AS sent
               FROM organizations o
               WHERE o.status = 'active' AND o.daily_limit > 0 AND o.daily_limit < %s
                 AND o.score IS NOT NULL AND o.score >= %s
                 AND (o.limit_grown_at IS NULL OR o.limit_grown_at < NOW() - INTERVAL '20 hours')""",
            (cap, good)).fetchall()
        for r in rows:
            if r["sent"] < r["daily_limit"] * 0.7:
                continue   # лимит не мешает — растить незачем
            new = min(cap, int(r["daily_limit"] * (1 + growth)) + 1)
            conn.execute("UPDATE organizations SET daily_limit = %s, limit_grown_at = NOW() WHERE id = %s",
                         (new, r["id"]))
            grown.append({"org_id": r["id"], "from": r["daily_limit"], "to": new})
    for g in grown:
        audit.log_action("org.limit_grow", f"org:{g['org_id']}", g, actor="system")
    return grown


# ---------- Админка ----------

def list_clients(limit: int = 500) -> list[dict]:
    with pool.connection() as conn:
        return conn.execute(
            """SELECT o.id, o.name, o.status, o.paused_reason, o.daily_limit, o.created_at, o.trust, o.trust_mode, o.trust_at,
                      o.tariff_id,
                      t.name AS tariff_name, o.balance, o.note, o.score, o.score_details, o.score_at, o.own_fallback,
                      (SELECT COALESCE(array_agg(n.id ORDER BY n.id), '{}') FROM mta_nodes n
                       WHERE n.org_id = o.id) AS own_nodes,
                      (SELECT u.email FROM org_members m JOIN users u ON u.id = m.user_id
                       WHERE m.org_id = o.id AND m.role = 'owner' ORDER BY m.created_at LIMIT 1) AS owner_email,
                      (SELECT COUNT(*)::int FROM messages x WHERE x.org_id = o.id
                         AND x.created_at > NOW() - INTERVAL '1 day') AS sent_today
               FROM organizations o LEFT JOIN tariffs t ON t.id = o.tariff_id
               ORDER BY o.id DESC LIMIT %s""", (limit,)).fetchall()


def update_client(org_id: int, data: dict) -> dict:
    fields, params = [], []
    if "name" in data:
        name = str(data["name"] or "").strip()
        if len(name) < 2:
            raise DomainError("invalid", 422)
        fields.append("name = %s"); params.append(name[:120])  # noqa: E702
    if "status" in data:
        if data["status"] not in STATUSES:
            raise DomainError("invalid", 422)
        fields.append("status = %s"); params.append(data["status"])  # noqa: E702
        fields.append("paused_reason = %s"); params.append(str(data.get("paused_reason") or "")[:300])  # noqa: E702
    if "daily_limit" in data:
        fields.append("daily_limit = %s"); params.append(max(int(data["daily_limit"]), 0))  # noqa: E702
    if "trust" in data:   # перевод между стартовыми и основными пулами (перетаскивание на доске)
        if data["trust"] not in TRUST_LEVELS:
            raise DomainError("invalid", 422)
        fields.append("trust_at = CASE WHEN trust <> %s THEN NOW() ELSE trust_at END")
        params.append(data["trust"])
        fields.append("trust = %s"); params.append(data["trust"])  # noqa: E702
    if "trust_mode" in data:
        if data["trust_mode"] not in TRUST_MODES:
            raise DomainError("invalid", 422)
        fields.append("trust_mode = %s"); params.append(data["trust_mode"])  # noqa: E702
    if "own_fallback" in data:
        if data["own_fallback"] not in ("wait", "shared"):
            raise DomainError("invalid", 422)
        fields.append("own_fallback = %s"); params.append(data["own_fallback"])  # noqa: E702
    if "note" in data:
        fields.append("note = %s"); params.append(str(data["note"] or "")[:1000])  # noqa: E702
    with pool.connection() as conn, conn.transaction():
        if "tariff_id" in data:
            tid = data["tariff_id"] or None
            if tid and conn.execute("SELECT 1 FROM tariffs WHERE id = %s", (tid,)).fetchone() is None:
                raise DomainError("not_found", 404)
            fields.append("tariff_id = %s"); params.append(tid)  # noqa: E702
            if tid and "daily_limit" not in data:
                # лимит тарифа — если у тарифа он задан
                t = conn.execute("SELECT daily_limit FROM tariffs WHERE id = %s", (tid,)).fetchone()
                if t["daily_limit"]:
                    fields.append("daily_limit = %s"); params.append(t["daily_limit"])  # noqa: E702
        if not fields:
            raise DomainError("invalid", 422)
        row = conn.execute(f"UPDATE organizations SET {', '.join(fields)} WHERE id = %s RETURNING id",
                           (*params, org_id)).fetchone()
        if row is None:
            raise DomainError("not_found", 404)
    if data.get("status") == "active":
        resolve_alert(f"org_autopause:{org_id}")
    return {"ok": True}


def setup_new_client(conn, org_id: int) -> None:
    """Новый клиент: стартовый лимит, тариф по умолчанию. Уровень доверия — стартовый (по умолчанию в базе)."""
    from app.billing import default_tariff_id  # noqa: PLC0415
    conn.execute("""UPDATE organizations SET daily_limit = %s,
                        tariff_id = (SELECT id FROM tariffs WHERE id = %s AND active) WHERE id = %s""",
                 (int(_num("client_start_limit", 1000)), default_tariff_id(), org_id))
