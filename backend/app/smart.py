"""Умная отправка (этап 5).

  • Провайдер получателя по MX: корпоративная почта на Google Workspace, Яндекс 360, VK WorkSpace, Microsoft 365
    считается тем же провайдером, что и gmail.com / yandex.ru / mail.ru / outlook.com (кэш mx_cache, 7 дней).
  • Реакция на ответы серверов (раз в минуту, окно 15 минут / час):
      5xx «блок / спам / репутация» или высокая доля отказов → выход снимается у провайдера на N часов + тревога;
      421 / 4.7.x «слишком быстро» → тормоз: потолок писем в час на выход × провайдер на час.
    Блоки и тормоза лежат в exit_blocks и уходят на узлы в node_config — KumoMTA применяет их за минуту:
    заблокированный IP выпадает из пула для этого провайдера, письма идут через остальные IP или запасной выход.
    Восстановление — само, по истечении срока.
  • Автопрогрев (раз в сутки): потолки IP в прогреве растут при хороших показателях и режутся вдвое при плохих;
    IP, у которого все потолки выше цели, переводится в «в работе».
"""
import logging
import re

import dns.exception
import dns.resolver

from app import audit
from app.alerts import raise_alert, resolve_alert
from app.db import pool
from app.errors import DomainError
from app.routing import MX_SUFFIXES, PROVIDER_DOMAINS, PROVIDERS, ip_exit, provider_case_sql
from app.settings_store import get_setting

log = logging.getLogger("app.smart")

# Ответы, означающие блок по репутации IP (а не проблему конкретного адреса)
BLOCK_RE = (r"block|blacklist|spamhaus|barracuda|spamcop|reputation|unsolicited|spam|banned|"
            r"5\.7\.1[^0-9]|5\.7\.350|5\.7\.606|5\.7\.708|rbl|dnsbl|not allowed to send")
# «Слишком быстро / попробуйте позже»
THROTTLE_RE = (r"4\.7\.0|4\.7\.28|too many|rate ?limit|ratelimit|try (again )?later|throttl|"
               r"temporarily (deferred|rejected)|exceeded|421[ -]")
# Отказы из-за адреса (несуществующий ящик) — не про репутацию IP
UNKNOWN_RE = r"5\.1\.[0-9]|user unknown|no such user|does not exist|mailbox unavailable|not found|invalid recipient"

PROVIDER_TITLES = {"google": "Gmail", "mailru": "Mail.ru", "yandex": "Яндекс", "outlook": "Outlook",
                   "other": "остальные", "*": "все провайдеры"}


def _int(key: str, default: int) -> int:
    try:
        return int(float(get_setting(key, str(default))))
    except ValueError:
        return default


def _float(key: str, default: float) -> float:
    try:
        return float(get_setting(key, str(default)))
    except ValueError:
        return default


# ---------- Провайдер по MX ----------

def provider_by_mx(host: str) -> str:
    host = host.lower().rstrip(".")
    for m in MX_SUFFIXES:
        if host.endswith(m["suffix"]) or host == m["suffix"].lstrip("."):
            return m["provider"]
    return "other"


def resolve_mx(domain: str) -> tuple[str, str]:
    try:
        answers = dns.resolver.resolve(domain, "MX", lifetime=5)
        hosts = [str(r.exchange).rstrip(".").lower() for r in sorted(answers, key=lambda r: r.preference)]
    except (dns.exception.DNSException, ValueError):
        return "other", ""
    for h in hosts:
        prov = provider_by_mx(h)
        if prov != "other":
            return prov, h
    return "other", hosts[0] if hosts else ""


def refresh_mx(limit: int = 300) -> None:
    """Расписание: домены получателей за сутки без свежей записи в кэше."""
    known = {d for ds in PROVIDER_DOMAINS.values() for d in ds}
    with pool.connection() as conn:
        rows = conn.execute(
            """SELECT DISTINCT m.to_domain AS domain FROM messages m
               LEFT JOIN mx_cache c ON c.domain = m.to_domain
               WHERE m.created_at > NOW() - INTERVAL '1 day' AND m.to_domain <> ''
                 AND (c.domain IS NULL OR c.checked_at < NOW() - INTERVAL '7 days')
               LIMIT %s""", (limit + len(known),)).fetchall()
    domains = [r["domain"] for r in rows if r["domain"] not in known][:limit]
    for d in domains:
        prov, mx = resolve_mx(d)
        with pool.connection() as conn:
            conn.execute(
                """INSERT INTO mx_cache (domain, provider, mx, checked_at) VALUES (%s, %s, %s, NOW())
                   ON CONFLICT (domain) DO UPDATE SET provider = EXCLUDED.provider, mx = EXCLUDED.mx,
                   checked_at = NOW()""", (d, prov, mx[:255]))


def mx_domain_providers(conn) -> dict[str, str]:
    rows = conn.execute("SELECT domain, provider FROM mx_cache WHERE provider <> 'other' "
                        "ORDER BY checked_at DESC LIMIT 50000").fetchall()
    return {r["domain"]: r["provider"] for r in rows}


# ---------- Блоки и тормоза ----------

def active_blocks(conn) -> list[dict]:
    return conn.execute(
        """SELECT id, exit, provider, kind, max_per_hour, reason, response, auto, until, created_at
           FROM exit_blocks WHERE lifted_at IS NULL AND until > NOW() ORDER BY created_at DESC""").fetchall()


def _key(exit_name: str, provider: str, kind: str) -> str:
    return f"{kind}:{exit_name}:{provider}"


def add_block(exit_name: str, provider: str, kind: str, hours: float, reason: str, *, response: str = "",
              max_per_hour: int | None = None, auto: bool = True) -> int:
    if kind not in ("block", "throttle") or provider not in ("*", "other", *PROVIDERS):
        raise DomainError("invalid", 422)
    if kind == "throttle" and not max_per_hour:
        raise DomainError("invalid", 422)
    with pool.connection() as conn:
        row = conn.execute(
            """INSERT INTO exit_blocks (exit, provider, kind, max_per_hour, reason, response, auto, until)
               VALUES (%s, %s, %s, %s, %s, %s, %s, NOW() + make_interval(mins => %s)) RETURNING id""",
            (exit_name, provider, kind, max_per_hour, reason[:300], response[:500], auto, int(hours * 60))).fetchone()
    return row["id"]


def lift_block(block_id: int) -> None:
    with pool.connection() as conn:
        row = conn.execute("UPDATE exit_blocks SET lifted_at = NOW() WHERE id = %s AND lifted_at IS NULL "
                           "RETURNING exit, provider, kind", (block_id,)).fetchone()
    if row is None:
        raise DomainError("not_found", 404)
    resolve_alert(_key(row["exit"], row["provider"], row["kind"]))


def node_blocks(conn) -> tuple[dict, dict]:
    """Для node_config: {exit: {provider: true}} и тормоза {exit: {provider: писем в час}}."""
    blocked: dict[str, dict] = {}
    throttles: dict[str, dict] = {}
    for b in active_blocks(conn):
        if b["kind"] == "block":
            blocked.setdefault(b["exit"], {})[b["provider"]] = True
        else:
            prov = "default" if b["provider"] in ("*", "other") else b["provider"]
            cur = throttles.setdefault(b["exit"], {}).get(prov)
            throttles[b["exit"]][prov] = min(cur, b["max_per_hour"]) if cur else b["max_per_hour"]
    return blocked, throttles


def analyze() -> None:
    """Расписание, раз в минуту: смотрим ответы серверов по выходам × провайдерам."""
    if get_setting("smart_enabled", "1") != "1":
        return
    block_min, throttle_min = _int("smart_block_min", 3), _int("smart_throttle_min", 10)
    hours = _float("smart_block_hours", 6)
    bounce_pct, min_sent = _float("autopause_ip_bounce_pct", 10), _int("autopause_ip_min_sent", 50)
    case = provider_case_sql("m.to_domain")
    with pool.connection() as conn:
        rows = conn.execute(
            f"""SELECT e.egress, {case} AS provider,
                  COUNT(*) FILTER (WHERE e.occurred_at > NOW() - INTERVAL '15 minutes')::int AS attempts15,
                  COUNT(*) FILTER (WHERE e.occurred_at > NOW() - INTERVAL '15 minutes' AND e.type = 'bounced'
                                   AND e.response ~* %(block)s AND e.response !~* %(unknown)s)::int AS block15,
                  COUNT(*) FILTER (WHERE e.occurred_at > NOW() - INTERVAL '15 minutes' AND e.type = 'deferred'
                                   AND e.response ~* %(throttle)s)::int AS throttle15,
                  COUNT(*) FILTER (WHERE e.occurred_at > NOW() - INTERVAL '1 hour'
                                   AND e.type IN ('delivered', 'bounced'))::int AS sent_hour,
                  COUNT(*) FILTER (WHERE e.occurred_at > NOW() - INTERVAL '1 hour' AND e.type = 'delivered')::int
                      AS delivered_hour,
                  COUNT(*) FILTER (WHERE e.occurred_at > NOW() - INTERVAL '1 hour' AND e.type = 'bounced'
                                   AND e.response !~* %(unknown)s)::int AS rep_bounced_hour,
                  (ARRAY_AGG(e.response ORDER BY e.occurred_at DESC)
                      FILTER (WHERE e.type IN ('bounced', 'deferred') AND e.response <> ''))[1] AS sample
               FROM message_events e JOIN messages m ON m.id = e.message_id
               WHERE e.occurred_at > NOW() - INTERVAL '1 hour' AND (e.egress LIKE 'ip-%%' OR e.egress LIKE 'ext-%%')
                 AND e.type IN ('delivered', 'bounced', 'deferred')
               GROUP BY 1, 2""",
            {"block": BLOCK_RE, "throttle": THROTTLE_RE, "unknown": UNKNOWN_RE}).fetchall()
        active = {(b["exit"], b["provider"], b["kind"]): b for b in active_blocks(conn)}
        expired = conn.execute(
            """SELECT DISTINCT exit, provider, kind FROM exit_blocks
               WHERE lifted_at IS NULL AND until BETWEEN NOW() - INTERVAL '10 minutes' AND NOW()""").fetchall()
    for x in expired:
        if (x["exit"], x["provider"], x["kind"]) not in active:
            resolve_alert(_key(x["exit"], x["provider"], x["kind"]))

    for r in rows:
        exit_name, prov = r["egress"], r["provider"]
        title = PROVIDER_TITLES.get(prov, prov)
        if (exit_name, prov, "block") in active or (exit_name, "*", "block") in active:
            continue
        reason = ""
        if r["block15"] >= block_min and r["block15"] * 10 >= r["attempts15"] * 3:
            reason = f"{r['block15']} отказов «блок/спам» за 15 минут"
        elif r["sent_hour"] >= min_sent and r["rep_bounced_hour"] * 100 >= r["sent_hour"] * bounce_pct:
            reason = f"отказов {round(r['rep_bounced_hour'] * 100 / r['sent_hour'])}% за час"
        if reason:
            add_block(exit_name, prov, "block", hours, reason, response=r["sample"] or "")
            raise_alert("exit_blocked",
                        f"Выход {exit_name} снят у провайдера {title} на {hours:g} ч: {reason}.\n"
                        f"Ответ сервера: {(r['sample'] or '—')[:300]}\nПисьма идут через другие выходы.",
                        level="critical", dedupe_key=_key(exit_name, prov, "block"))
            audit.log_action("smart.block", exit_name, {"provider": prov, "reason": reason}, actor="system")
            continue
        if r["throttle15"] >= throttle_min and r["throttle15"] * 5 >= r["attempts15"]:
            old = active.get((exit_name, prov, "throttle"))
            # потолок: половина того, что реально доставили за час, но не меньше 10; повторный — ещё вдвое
            base = old["max_per_hour"] if old else max(r["delivered_hour"], 20)
            limit = max(10, base // 2)
            if old and old["created_at"] and limit >= old["max_per_hour"]:
                continue
            add_block(exit_name, prov, "throttle", 1, f"{r['throttle15']} ответов «слишком быстро» за 15 минут",
                      response=r["sample"] or "", max_per_hour=limit)
            raise_alert("exit_throttled",
                        f"Выход {exit_name}: {title} просит сбавить скорость. Потолок {limit} писем/ч на час.\n"
                        f"Ответ: {(r['sample'] or '—')[:200]}",
                        level="warning", dedupe_key=_key(exit_name, prov, "throttle"))
            audit.log_action("smart.throttle", exit_name, {"provider": prov, "max_per_hour": limit}, actor="system")


# ---------- Автопрогрев ----------

def warmup_step() -> list[dict]:
    """Расписание, раз в сутки. Возвращает список изменений (для журнала и проверки)."""
    if get_setting("warmup_auto", "1") != "1":
        return []
    growth = _float("warmup_growth_pct", 30) / 100
    target = _int("warmup_target_per_hour", 1000)
    bad_pct = _float("autopause_ip_bounce_pct", 10) / 2
    case = provider_case_sql("m.to_domain")
    with pool.connection() as conn:
        ips = conn.execute("SELECT id, ip FROM ip_addresses WHERE status = 'warmup' ORDER BY id").fetchall()
        if not ips:
            return []
        limits = conn.execute("SELECT ip_id, provider, max_per_hour FROM warmup_limits").fetchall()
        stats = conn.execute(
            f"""SELECT e.egress, {case} AS provider,
                   COUNT(*) FILTER (WHERE e.type IN ('delivered', 'bounced'))::int AS sent,
                   COUNT(*) FILTER (WHERE e.type = 'bounced' AND e.response !~* %(unknown)s)::int AS bounced,
                   COUNT(*) FILTER (WHERE e.type = 'complained')::int AS complained
                FROM message_events e JOIN messages m ON m.id = e.message_id
                WHERE e.occurred_at > NOW() - INTERVAL '1 day' AND e.egress LIKE 'ip-%%'
                GROUP BY 1, 2""", {"unknown": UNKNOWN_RE}).fetchall()
        # жалобы приходят без egress — считаем по письмам, ушедшим через этот IP
        complaints = conn.execute(
            f"""SELECT m.egress, {case} AS provider, COUNT(*)::int AS n
                FROM message_events e JOIN messages m ON m.id = e.message_id
                WHERE e.type = 'complained' AND e.occurred_at > NOW() - INTERVAL '1 day' AND m.egress LIKE 'ip-%'
                GROUP BY 1, 2""").fetchall()
        blocks = conn.execute(
            "SELECT DISTINCT exit, provider FROM exit_blocks WHERE created_at > NOW() - INTERVAL '1 day'").fetchall()
    common = {r["provider"]: r["max_per_hour"] for r in limits if r["ip_id"] is None}
    st = {(r["egress"], r["provider"]): r for r in stats}
    comp = {(r["egress"], r["provider"]): r["n"] for r in complaints}
    blocked = {(b["exit"], b["provider"]) for b in blocks}
    changes = []
    for a in ips:
        name = ip_exit(a["ip"])
        own = {r["provider"]: r["max_per_hour"] for r in limits if r["ip_id"] == a["id"]}
        caps = {p: own.get(p, common.get(p)) for p in ("default", *PROVIDERS)}
        all_good, new_caps = True, {}
        for p, cap in caps.items():
            if not cap:
                continue
            sp = "other" if p == "default" else p
            s = st.get((name, sp)) or {"sent": 0, "bounced": 0}
            sent = s["sent"]
            complained = comp.get((name, sp), 0)
            bad = ((name, sp) in blocked or (name, "*") in blocked
                   or (sent >= 20 and s["bounced"] * 100 > sent * bad_pct)
                   or (sent >= 200 and complained * 1000 > sent))
            if bad:
                new = max(10, cap // 2)
                all_good = False
            elif sent >= cap * 4:          # IP реально нагружен — можно расти
                new = int(cap * (1 + growth)) + 1
            else:
                new = cap
            new_caps[p] = new
            if new != cap:
                changes.append({"ip": a["ip"], "provider": p, "from": cap, "to": new, "bad": bad, "sent": sent})
                with pool.connection() as conn:
                    conn.execute(
                        """INSERT INTO warmup_limits (ip_id, provider, max_per_hour) VALUES (%s, %s, %s)
                           ON CONFLICT (COALESCE(ip_id, 0), provider) DO UPDATE
                           SET max_per_hour = EXCLUDED.max_per_hour, updated_at = NOW()""", (a["id"], p, new))
        if all_good and new_caps and min(new_caps.values()) >= target:
            with pool.connection() as conn:
                conn.execute("UPDATE ip_addresses SET status = 'active' WHERE id = %s", (a["id"],))
            changes.append({"ip": a["ip"], "status": "active"})
            raise_alert("ip_warmed", f"IP {a['ip']} прогрет: все потолки ≥ {target}/ч, статус «в работе».",
                        level="info")
    if changes:
        audit.log_action("warmup.auto", "ips", {"changes": changes[:100]}, actor="system")
        lines = [f"{c['ip']}: {PROVIDER_TITLES.get(c['provider'], 'прочие') if 'provider' in c else ''} "
                 f"{c.get('from', '')}→{c.get('to', c.get('status'))}" for c in changes[:20]]
        raise_alert("warmup", "Автопрогрев за сутки:\n" + "\n".join(lines), level="info")
    return changes
