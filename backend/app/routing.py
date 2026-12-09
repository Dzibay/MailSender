"""Выходы и маршруты (этап 4).

Выход — имя пула в KumoMTA, через который уходит письмо:
  • пул целиком (все его IP): уровень × поток —
    основной transactional / bulk (проверенные клиенты), стартовый start-* (новые и сомнительные),
    запасной spare-* (куда уходят письма, которые основной не может отправить);
  • один IP: ip-1-2-3-4;
  • внешний сервис: ext-<имя> (SMTP-релей с логином).
Правила routing_rules (поток × провайдер × клиент → выходы с весами) и потолки прогрева уходят на узлы
в node_config; KumoMTA перечитывает их раз в минуту — перезапуск не нужен.
"""
import base64
import json
import smtplib
import socket
import ssl
import urllib.error
import urllib.request

from psycopg.types.json import Jsonb

from app.config import settings
from app.db import pool
from app.errors import DomainError
from app.token_crypto import decrypt_secret, encrypt_secret

STREAMS = ("transactional", "bulk")
STREAM_POOLS = ("transactional", "bulk", "start-transactional", "start-bulk", "spare-transactional", "spare-bulk")
POOL_TITLES = {
    "transactional": "Основной · транзакционный", "bulk": "Основной · массовый",
    "start-transactional": "Стартовый · транзакционный", "start-bulk": "Стартовый · массовый",
    "spare-transactional": "Запасной · транзакционный", "spare-bulk": "Запасной · массовый",
}


def other_stream(stream: str) -> str:
    return "bulk" if stream == "transactional" else "transactional"


PROVIDERS = ("google", "mailru", "yandex", "outlook")

# Провайдер по домену получателя (этап 5 дополнит определением по MX)
PROVIDER_DOMAINS = {
    "google": ["gmail.com", "googlemail.com"],
    "mailru": ["mail.ru", "bk.ru", "list.ru", "inbox.ru", "internet.ru", "my.com"],
    "yandex": ["yandex.ru", "ya.ru", "yandex.com", "yandex.by", "yandex.kz", "yandex.ua", "narod.ru"],
    "outlook": ["outlook.com", "hotmail.com", "live.com", "msn.com", "outlook.ru", "hotmail.ru"],
}
# Провайдер по имени MX-сервера (для потолков прогрева на узле)
MX_SUFFIXES = [
    {"suffix": ".google.com", "provider": "google"}, {"suffix": ".googlemail.com", "provider": "google"},
    {"suffix": ".mail.ru", "provider": "mailru"},
    {"suffix": ".yandex.ru", "provider": "yandex"}, {"suffix": ".yandex.net", "provider": "yandex"},
    {"suffix": ".outlook.com", "provider": "outlook"},
]


def ip_exit(ip: str) -> str:
    return "ip-" + ip.replace(".", "-").replace(":", "-")


def provider_of(domain: str) -> str:
    domain = domain.lower()
    for prov, domains in PROVIDER_DOMAINS.items():
        if domain in domains:
            return prov
    return "other"


def provider_case_sql(column: str) -> str:
    """CASE … для группировки по провайдеру в SQL."""
    parts = [f"WHEN {column} IN ({', '.join(repr(d) for d in ds)}) THEN '{p}'" for p, ds in PROVIDER_DOMAINS.items()]
    # корпоративная почта на Google / Яндекс / VK / Microsoft — по кэшу MX (этап 5)
    return (f"CASE {' '.join(parts)} ELSE COALESCE((SELECT c.provider FROM mx_cache c WHERE c.domain = {column}), "
            f"'other') END")


# ---------- Конфигурация узла ----------

def _sent_today_ext(conn) -> dict[str, int]:
    rows = conn.execute(
        """SELECT egress, COUNT(*)::int AS n FROM message_events
           WHERE occurred_at > date_trunc('day', NOW()) AND egress LIKE 'ext-%'
             AND type IN ('delivered', 'bounced') GROUP BY egress""").fetchall()
    return {r["egress"]: r["n"] for r in rows}   # временные отказы (повторы) лимит не тратят


def build_node_config(conn, node: str) -> dict:
    # IP личного сервера клиента — весь его выход own-<org>, в общие пулы не входят
    ips = conn.execute(
        """SELECT a.id, a.ip, a.ptr_name, a.weight, a.status,
                  CASE WHEN n.org_id IS NOT NULL THEN 'own-' || n.org_id ELSE p.name END AS pool
           FROM ip_addresses a JOIN mta_nodes n ON n.id = a.node_id
           LEFT JOIN ip_pools p ON p.id = a.pool_id
           WHERE n.name = %s AND a.status <> 'retired' AND (p.name IS NOT NULL OR n.org_id IS NOT NULL)
           ORDER BY a.id""",
        (node,)).fetchall()
    sources, pools, limits = {}, {}, {}
    live = [r for r in ips if r["status"] in ("warmup", "active")]
    for r in live:
        name = ip_exit(r["ip"])
        sources[name] = {"source_address": r["ip"], "ehlo_domain": r["ptr_name"]}
        pools.setdefault(r["pool"], []).append({"name": name, "weight": max(r["weight"], 1)})

    # потолки прогрева: свои у IP важнее общих
    rows = conn.execute("SELECT ip_id, provider, max_per_hour FROM warmup_limits").fetchall()
    common = {r["provider"]: r["max_per_hour"] for r in rows if r["ip_id"] is None}
    own: dict[int, dict] = {}
    for r in rows:
        if r["ip_id"] is not None:
            own.setdefault(r["ip_id"], {})[r["provider"]] = r["max_per_hour"]
    for r in live:
        if r["status"] == "warmup" or r["id"] in own:
            lim = {**(common if r["status"] == "warmup" else {}), **own.get(r["id"], {})}
            if lim:
                limits[ip_exit(r["ip"])] = lim

    # выход «один IP»: если IP на паузе — его очередь уходит через остальные IP того же пула
    for r in ips:
        name = ip_exit(r["ip"])
        if r["status"] in ("warmup", "active"):
            pools[name] = [{"name": name, "weight": 1}]
        elif pools.get(r["pool"]):
            pools[name] = pools[r["pool"]]

    externals = {}
    sent_ext = _sent_today_ext(conn)
    usable_ext = set()
    for e in conn.execute("SELECT * FROM external_routes ORDER BY priority, id").fetchall():
        name = "ext-" + e["name"]
        externals[name] = {"host": e["host"], "port": e["port"], "username": e["username"],
                           "password": decrypt_secret(e["password_enc"])}
        sources[name] = {"source_address": "", "ehlo_domain": ""}
        pools[name] = [{"name": name, "weight": 1}]
        if e["enabled"] and (e["daily_limit"] <= 0 or sent_ext.get(name, 0) < e["daily_limit"]):
            usable_ext.add(name)

    def usable(exit_name: str) -> bool:
        if exit_name.startswith("ext-"):
            return exit_name in usable_ext
        if exit_name.startswith("ip-"):
            return exit_name in sources
        return bool(pools.get(exit_name))

    routes, start_rules = [], []
    for rule in _rules(conn, only_enabled=True):
        exits = [{"name": x["exit"], "weight": int(x["weight"])} for x in rule["exits"]
                 if int(x.get("weight") or 0) > 0 and usable(x["exit"])]
        if not exits:
            continue
        route = {"stream": rule["stream"], "provider": rule["provider"], "org": rule["org_id"] or 0, "exits": exits}
        # правило для стартового уровня (схема «Стартовые · …») — ниже размножается на каждого стартового клиента
        (start_rules if rule["trust"] == "start" and not rule["org_id"] else routes).append(route)
    from app import smart  # noqa: PLC0415 — smart импортирует routing
    from app.settings_store import get_setting  # noqa: PLC0415

    at = sum(1 for r in routes if r["org"])
    extra = []
    # личный сервер: после собственных правил клиента — все его письма через свои IP
    own_orgs = set()
    for o in own_servers(conn):
        if usable(own_exit(o)):
            own_orgs.add(o)
            extra.append({"stream": "*", "provider": "*", "org": o, "exits": [{"name": own_exit(o), "weight": 1}]})
    # стартовый уровень доверия (новые и сомнительные) — после собственных правил клиента: сначала правила
    # стартовых потоков со схемы, без них — стартовые пулы своего потока, чтобы не портили основные IP.
    # Пул потока пуст — стартовый пул другого потока; оба пусты — основные пулы.
    start_orgs = [o["id"] for o in conn.execute("SELECT id FROM organizations WHERE trust = 'start' ORDER BY id")
                  if o["id"] not in own_orgs]
    tier_routes = list(start_rules)
    for stream in STREAMS:
        if any(r["provider"] == "*" and r["stream"] in (stream, "*") for r in start_rules):
            continue
        name = next((p for p in (f"start-{stream}", f"start-{other_stream(stream)}") if usable(p)), None)
        if name:
            tier_routes.append({"stream": stream, "provider": "*", "exits": [{"name": name, "weight": 1}]})
    extra += [{**r, "org": o} for o in start_orgs for r in tier_routes]
    routes[at:at] = extra
    # основной пул потока пуст — письма потока идут основным пулом другого потока (а не ждут в очереди)
    for stream in STREAMS:
        if not usable(stream) and usable(other_stream(stream)):
            routes.append({"stream": stream, "provider": "*", "org": 0,
                           "exits": [{"name": other_stream(stream), "weight": 1}]})

    # блоки и тормоза умной отправки: выход × провайдер
    blocks, throttles = smart.node_blocks(conn)
    for exit_name, per in throttles.items():
        cur = limits.setdefault(exit_name, {})
        for prov, n in per.items():
            cur[prov] = min(cur[prov], n) if cur.get(prov) else n
    # запасной выход у каждого потока свой; он нужен только основным пулам и их IP —
    # стартовые, запасные и личные выходы письма не перекидывают
    failover_streams = {}
    for stream in STREAMS:
        f = get_setting(f"failover_{stream}", f"spare-{stream}").strip()
        failover_streams[stream] = f if f and usable(f) else ""
    failover_of = {p: failover_streams.get(p, "") for p in STREAM_POOLS}
    for r in ips:
        failover_of[ip_exit(r["ip"])] = failover_streams.get(r["pool"], "")
    failover_of.update({own_exit(o): "" for o in own_orgs})
    try:
        attempts = max(int(get_setting("failover_attempts", "3")), 1)
    except ValueError:
        attempts = 3

    domain_providers = {**smart.mx_domain_providers(conn),
                        **{d: p for p, ds in PROVIDER_DOMAINS.items() for d in ds}}
    return {"sources": sources, "pools": pools, "externals": externals, "routes": routes, "limits": limits,
            "domain_providers": domain_providers, "mx_providers": MX_SUFFIXES, "blocks": blocks,
            "failover_of": failover_of, "failover_streams": failover_streams,
            "failover": failover_streams["transactional"],   # для узлов со старой политикой
            "failover_attempts": attempts}


def own_exit(org_id: int) -> str:
    return f"own-{org_id}"


def own_servers(conn) -> dict[int, list[str]]:
    """Клиенты с личными серверами: org_id → имена их узлов."""
    out: dict[int, list[str]] = {}
    for r in conn.execute("SELECT org_id, name FROM mta_nodes WHERE org_id IS NOT NULL ORDER BY id").fetchall():
        out.setdefault(r["org_id"], []).append(r["name"])
    return out


def _rules(conn, only_enabled: bool = False) -> list[dict]:
    """Самые точные правила первыми: клиент → провайдер → поток."""
    return conn.execute(
        f"""SELECT r.id, r.stream, r.provider, r.org_id, r.trust, o.name AS org_name, r.exits, r.enabled, r.note,
                   r.updated_at
            FROM routing_rules r LEFT JOIN organizations o ON o.id = r.org_id
            {'WHERE r.enabled' if only_enabled else ''}
            ORDER BY (r.org_id IS NOT NULL) DESC, (r.provider <> '*') DESC, (r.stream <> '*') DESC, r.id""").fetchall()


# ---------- Правила ----------

def known_exits(conn) -> set[str]:
    names = set(STREAM_POOLS)
    names |= {ip_exit(r["ip"]) for r in conn.execute("SELECT ip FROM ip_addresses").fetchall()}
    names |= {"ext-" + r["name"] for r in conn.execute("SELECT name FROM external_routes").fetchall()}
    names |= {own_exit(o) for o in own_servers(conn)}
    return names


def owned_exits(conn) -> dict[str, int]:
    """Выходы личных серверов (own-<org> и их IP) → клиент. Другим клиентам и общим правилам их давать нельзя."""
    out = {own_exit(o): o for o in own_servers(conn)}
    for r in conn.execute("""SELECT a.ip, n.org_id FROM ip_addresses a JOIN mta_nodes n ON n.id = a.node_id
                             WHERE n.org_id IS NOT NULL""").fetchall():
        out[ip_exit(r["ip"])] = r["org_id"]
    return out


def save_rule(rule_id: int | None, stream: str, provider: str, org_id: int | None, exits: list[dict],
              enabled: bool, note: str, trust: str | None = None) -> dict:
    """trust: '*' — все клиенты, 'start' — только стартовый уровень (схема); None — не менять (при правке)."""
    if stream not in ("*", "transactional", "bulk") or provider not in ("*", "other", *PROVIDERS) \
            or trust not in (None, "*", "start"):
        raise DomainError("invalid", 422)
    clean = []
    with pool.connection() as conn:
        known, owned = known_exits(conn), owned_exits(conn)
        for x in exits:
            name, weight = str(x.get("exit") or ""), int(x.get("weight") or 0)
            if name not in known or not 0 <= weight <= 1000:
                raise DomainError("unknown_exit", 422)
            if name in owned and owned[name] != org_id:
                raise DomainError("exit_not_for_org", 422)
            if name not in {c["exit"] for c in clean}:
                clean.append({"exit": name, "weight": weight})
        if not clean:
            raise DomainError("invalid", 422)
        params = (stream, provider, org_id, Jsonb(clean), enabled, note[:300])
        if rule_id:
            row = conn.execute(
                """UPDATE routing_rules SET stream = %s, provider = %s, org_id = %s, exits = %s, enabled = %s,
                       note = %s, trust = COALESCE(%s, trust), updated_at = NOW() WHERE id = %s RETURNING id""",
                (*params, trust, rule_id)).fetchone()
            if row is None:
                raise DomainError("not_found", 404)
        else:
            row = conn.execute(
                """INSERT INTO routing_rules (stream, provider, org_id, exits, enabled, note, trust)
                   VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id""", (*params, trust or "*")).fetchone()
    return {"id": row["id"]}


def delete_rule(rule_id: int) -> None:
    with pool.connection() as conn:
        if conn.execute("DELETE FROM routing_rules WHERE id = %s", (rule_id,)).rowcount == 0:
            raise DomainError("not_found", 404)


# ---------- Страница «Выходы» ----------

def exits_overview() -> dict:
    case = provider_case_sql("m.to_domain")
    with pool.connection() as conn:
        ips = conn.execute(
            """SELECT a.id, a.ip, a.ptr_name, a.status, a.weight, a.ptr_ok, n.name AS node,
                      CASE WHEN n.org_id IS NOT NULL THEN 'own-' || n.org_id ELSE p.name END AS pool
               FROM ip_addresses a LEFT JOIN mta_nodes n ON n.id = a.node_id LEFT JOIN ip_pools p ON p.id = a.pool_id
               WHERE a.status <> 'retired' ORDER BY a.id""").fetchall()
        owners = conn.execute(
            """SELECT DISTINCT o.id, o.name FROM mta_nodes n JOIN organizations o ON o.id = n.org_id
               ORDER BY o.id""").fetchall()
        ext = conn.execute(
            """SELECT id, name, title, host, daily_limit, priority, enabled, last_check_at, last_check_ok,
                      last_check_text FROM external_routes ORDER BY priority, id""").fetchall()
        counts = conn.execute(
            """SELECT egress,
                      COUNT(*) FILTER (WHERE occurred_at > NOW() - INTERVAL '1 hour')::int AS hour,
                      COUNT(*) FILTER (WHERE occurred_at > date_trunc('day', NOW()))::int AS today,
                      COUNT(*)::int AS day
               FROM message_events WHERE occurred_at > NOW() - INTERVAL '1 day' AND egress <> ''
                 AND type IN ('delivered', 'bounced', 'deferred') GROUP BY egress""").fetchall()
        by_provider = conn.execute(
            f"""SELECT e.egress, {case} AS provider,
                       COUNT(*) FILTER (WHERE e.type = 'delivered')::int AS delivered,
                       COUNT(*) FILTER (WHERE e.type = 'bounced')::int AS bounced,
                       COUNT(*) FILTER (WHERE e.type = 'deferred')::int AS deferred,
                       (ARRAY_AGG(e.response ORDER BY e.occurred_at DESC) FILTER (WHERE e.response <> ''))[1] AS last_response
                FROM message_events e JOIN messages m ON m.id = e.message_id
                WHERE e.occurred_at > NOW() - INTERVAL '1 day' AND e.egress <> ''
                  AND e.type IN ('delivered', 'bounced', 'deferred')
                GROUP BY 1, 2""").fetchall()
        # средний поток в час за сутки — для прикидки нагрузки на выходы
        rate = conn.execute(
            f"""SELECT stream, {case} AS provider, (COUNT(*) / 24.0)::float AS per_hour
                FROM messages m WHERE created_at > NOW() - INTERVAL '1 day' GROUP BY 1, 2""").fetchall()
        limits = conn.execute("SELECT ip_id, provider, max_per_hour FROM warmup_limits ORDER BY provider").fetchall()
        rules = _rules(conn)
        orgs = conn.execute("SELECT id, name FROM organizations ORDER BY name").fetchall()
        from app import smart  # noqa: PLC0415
        blocks = smart.active_blocks(conn)
    stat = {r["egress"]: r for r in counts}
    prov: dict[str, dict] = {}
    for r in by_provider:
        prov.setdefault(r["egress"], {})[r["provider"]] = {k: r[k] for k in
                                                            ("delivered", "bounced", "deferred", "last_response")}
    common = {r["provider"]: r["max_per_hour"] for r in limits if r["ip_id"] is None}
    exits = []
    for name in STREAM_POOLS:
        members = [ip_exit(a["ip"]) for a in ips if a["pool"] == name and a["status"] in ("warmup", "active")]
        exits.append({"exit": name, "kind": "pool", "title": POOL_TITLES.get(name, name), "status": "active" if members else "empty",
                      "members": members})
    for o in owners:
        name = own_exit(o["id"])
        members = [ip_exit(a["ip"]) for a in ips if a["pool"] == name and a["status"] in ("warmup", "active")]
        exits.append({"exit": name, "kind": "pool", "title": f"личный: {o['name']}",
                      "status": "active" if members else "empty", "members": members})
    for a in ips:
        name = ip_exit(a["ip"])
        own = {r["provider"]: r["max_per_hour"] for r in limits if r["ip_id"] == a["id"]}
        exits.append({"exit": name, "kind": "ip", "id": a["id"], "title": a["ip"], "status": a["status"],
                      "pool": a["pool"], "node": a["node"], "ptr_ok": a["ptr_ok"],
                      "limits": {**(common if a["status"] == "warmup" else {}), **own}})
    for e in ext:
        name = "ext-" + e["name"]
        today = (stat.get(name) or {}).get("today", 0)
        exits.append({"exit": name, "kind": "ext", "id": e["id"], "title": e["title"] or e["name"],
                      "status": "active" if e["enabled"] else "paused", "daily_limit": e["daily_limit"],
                      "left_today": max(e["daily_limit"] - today, 0) if e["daily_limit"] else None,
                      "last_check_ok": e["last_check_ok"], "last_check_text": e["last_check_text"]})
    for x in exits:
        s = stat.get(x["exit"]) or {}
        x.update(hour=s.get("hour", 0), day=s.get("day", 0), providers=prov.get(x["exit"], {}))
    return {"exits": exits, "rules": rules, "rate": rate, "orgs": orgs, "providers": list(PROVIDERS),
            "blocks": blocks}


# ---------- Внешние маршруты ----------

def save_external(route_id: int | None, data: dict) -> dict:
    fields = {k: data[k] for k in ("title", "host", "port", "username", "daily_limit", "priority")}
    with pool.connection() as conn:
        if route_id:
            sets = ", ".join(f"{k} = %({k})s" for k in fields)
            if data.get("password"):
                sets += ", password_enc = %(password_enc)s"
            row = conn.execute(f"UPDATE external_routes SET {sets} WHERE id = %(id)s RETURNING id",
                               {**fields, "password_enc": encrypt_secret(data.get("password") or ""),
                                "id": route_id}).fetchone()
            if row is None:
                raise DomainError("not_found", 404)
        else:
            row = conn.execute(
                """INSERT INTO external_routes (name, title, host, port, username, password_enc, daily_limit, priority)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (name) DO NOTHING RETURNING id""",
                (data["name"], fields["title"], fields["host"], fields["port"], fields["username"],
                 encrypt_secret(data.get("password") or ""), fields["daily_limit"], fields["priority"])).fetchone()
            if row is None:
                raise DomainError("already_exists", 409)
    return {"id": row["id"]}


def list_external() -> list[dict]:
    with pool.connection() as conn:
        return conn.execute(
            """SELECT id, name, title, host, port, username, password_enc <> '' AS has_password, daily_limit, priority,
                      enabled, last_check_at, last_check_ok, last_check_text, created_at
               FROM external_routes ORDER BY priority, id""").fetchall()


def set_external_enabled(route_id: int, value: bool) -> None:
    with pool.connection() as conn:
        if conn.execute("UPDATE external_routes SET enabled = %s WHERE id = %s", (value, route_id)).rowcount == 0:
            raise DomainError("not_found", 404)


def delete_external(route_id: int) -> None:
    with pool.connection() as conn:
        row = conn.execute("SELECT name, enabled FROM external_routes WHERE id = %s", (route_id,)).fetchone()
        if row is None:
            raise DomainError("not_found", 404)
        if row["enabled"]:
            raise DomainError("exit_enabled", 409)   # сначала выключить: в очереди могут быть письма
        conn.execute("DELETE FROM external_routes WHERE id = %s", (route_id,))


def check_external(route_id: int) -> dict:
    """Подключение и вход по SMTP с главного сервера. Письмо не отправляется."""
    with pool.connection() as conn:
        e = conn.execute("SELECT * FROM external_routes WHERE id = %s", (route_id,)).fetchone()
    if e is None:
        raise DomainError("not_found", 404)
    ok, text = False, ""
    try:
        ctx = ssl.create_default_context()
        if e["port"] == 465:
            smtp = smtplib.SMTP_SSL(e["host"], e["port"], timeout=15, context=ctx)
        else:
            smtp = smtplib.SMTP(e["host"], e["port"], timeout=15)
            smtp.ehlo()
            smtp.starttls(context=ctx)
            smtp.ehlo()
        with smtp:
            if e["username"]:
                code, resp = smtp.login(e["username"], decrypt_secret(e["password_enc"]))
                text = f"{code} {resp.decode(errors='replace')}"
            else:
                text = "подключение и TLS — ок (без логина)"
            ok = True
    except smtplib.SMTPAuthenticationError as exc:
        text = f"логин не принят: {exc.smtp_code} {exc.smtp_error.decode(errors='replace')}"
    except (smtplib.SMTPException, OSError, ssl.SSLError) as exc:
        text = f"{type(exc).__name__}: {exc}"
    with pool.connection() as conn:
        conn.execute("UPDATE external_routes SET last_check_at = NOW(), last_check_ok = %s, last_check_text = %s "
                     "WHERE id = %s", (ok, text[:500], route_id))
    return {"ok": ok, "text": text[:500]}


# ---------- Потолки прогрева ----------

def set_warmup_limit(ip_id: int | None, provider: str, max_per_hour: int | None) -> None:
    """max_per_hour None — удалить свой потолок IP (останется общий)."""
    if provider not in ("default", *PROVIDERS):
        raise DomainError("invalid", 422)
    with pool.connection() as conn:
        if max_per_hour is None:
            if ip_id is None:
                raise DomainError("invalid", 422)
            conn.execute("DELETE FROM warmup_limits WHERE ip_id = %s AND provider = %s", (ip_id, provider))
            return
        conn.execute(
            """INSERT INTO warmup_limits (ip_id, provider, max_per_hour) VALUES (%s, %s, %s)
               ON CONFLICT (COALESCE(ip_id, 0), provider) DO UPDATE
               SET max_per_hour = EXCLUDED.max_per_hour, updated_at = NOW()""",
            (ip_id, provider, max_per_hour))


# ---------- PTR / FCrDNS ----------

def check_ptr(ip_id: int) -> dict:
    """PTR IP должен совпадать с ptr_name, а ptr_name — резолвиться обратно в этот IP (FCrDNS)."""
    with pool.connection() as conn:
        row = conn.execute("SELECT ip, ptr_name FROM ip_addresses WHERE id = %s", (ip_id,)).fetchone()
    if row is None:
        raise DomainError("not_found", 404)
    ptr, forward, problems = "", [], []
    try:
        ptr = socket.gethostbyaddr(row["ip"])[0].lower().rstrip(".")
    except OSError:
        problems.append("нет PTR-записи")
    if ptr:
        try:
            forward = sorted({i[4][0] for i in socket.getaddrinfo(ptr, None)})
        except OSError:
            problems.append(f"{ptr} не резолвится")
        if forward and row["ip"] not in forward:
            problems.append(f"{ptr} указывает на {', '.join(forward)}, а не на {row['ip']}")
        if row["ptr_name"] and ptr != row["ptr_name"]:
            problems.append(f"PTR = {ptr}, ожидали {row['ptr_name']} (EHLO)")
    ok = not problems
    with pool.connection() as conn:
        conn.execute("UPDATE ip_addresses SET ptr_ok = %s, ptr_checked_at = NOW() WHERE id = %s", (ok, ip_id))
    return {"ok": ok, "ptr": ptr, "forward": forward, "problems": problems}


def check_all_ptr() -> None:
    """Расписание воркера: раз в сутки по всем рабочим IP."""
    with pool.connection() as conn:
        ids = [r["id"] for r in conn.execute("SELECT id FROM ip_addresses WHERE status <> 'retired'").fetchall()]
    for ip_id in ids:
        check_ptr(ip_id)


# ---------- Очереди KumoMTA (admin API узлов) ----------

def _node(node_id: int) -> dict:
    with pool.connection() as conn:
        row = conn.execute("SELECT id, name, api_url FROM mta_nodes WHERE id = %s", (node_id,)).fetchone()
    if row is None:
        raise DomainError("not_found", 404)
    return row


def _kumo(api_url: str, method: str, path: str, body: dict | None = None):
    token = base64.b64encode(f"pochtar:{settings.mta_secret}".encode()).decode()
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(f"{api_url.rstrip('/')}{path}", data=data, method=method,
                                 headers={"Content-Type": "application/json", "Authorization": f"Basic {token}"})
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:  # noqa: S310 — адрес узла из нашей БД
            raw = resp.read()
    except urllib.error.HTTPError as exc:
        raise DomainError("mta_error", 502) from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise DomainError("node_unreachable", 502) from exc
    try:
        return json.loads(raw) if raw else {}
    except ValueError:
        return {}


def _queue_counts(metrics) -> list[dict]:
    """Из /metrics.json берём scheduled_count и ready_count по очередям. Формат читаем осторожно:
    {"scheduled_count": {"value": {"queue": {"имя": N}}}} или похожий."""
    out: dict[str, dict] = {}
    if not isinstance(metrics, dict):
        return []
    for metric, field in (("scheduled_count", "scheduled"), ("ready_count", "ready")):
        node = metrics.get(metric)
        value = node.get("value") if isinstance(node, dict) else None
        if not isinstance(value, dict):
            continue
        for _label, series in value.items():
            if not isinstance(series, dict):
                continue
            for name, n in series.items():
                if isinstance(n, (int, float)) and n:
                    out.setdefault(name, {"queue": name, "scheduled": 0, "ready": 0})[field] = int(n)
    return sorted(out.values(), key=lambda r: -(r["scheduled"] + r["ready"]))[:200]


def queues() -> list[dict]:
    with pool.connection() as conn:
        nodes = conn.execute("SELECT id, name, api_url, enabled FROM mta_nodes ORDER BY id").fetchall()
    result = []
    for n in nodes:
        item = {"id": n["id"], "name": n["name"], "enabled": n["enabled"], "ok": True, "error": "",
                "queues": [], "suspended": []}
        try:
            item["queues"] = _queue_counts(_kumo(n["api_url"], "GET", "/metrics.json"))
            sus = _kumo(n["api_url"], "GET", "/api/admin/suspend/v1")
            item["suspended"] = sus if isinstance(sus, list) else []
        except DomainError as exc:
            item.update(ok=False, error=exc.code)
        result.append(item)
    return result


def _targets(node_id: int | None) -> list[dict]:
    if node_id:
        return [_node(node_id)]
    with pool.connection() as conn:
        rows = conn.execute("SELECT id, name, api_url FROM mta_nodes WHERE enabled ORDER BY id").fetchall()
    if not rows:
        raise DomainError("no_nodes", 409)
    return rows


def _domains_for(provider: str, domain: str) -> list[str | None]:
    if provider:
        if provider not in PROVIDER_DOMAINS:
            raise DomainError("invalid", 422)
        return list(PROVIDER_DOMAINS[provider])
    return [domain.strip().lower() or None]


def suspend(node_id: int | None, provider: str, domain: str, tenant: str, minutes: int, reason: str) -> dict:
    """Пауза очереди: письма копятся в KumoMTA, не уходят. По провайдеру — все его домены."""
    if not (provider or domain or tenant):
        raise DomainError("invalid", 422)
    done = 0
    for n in _targets(node_id):
        for d in _domains_for(provider, domain):
            body = {"reason": reason or "пауза из админки", "duration": f"{minutes}m"}
            if d:
                body["domain"] = d
            if tenant:
                body["tenant"] = tenant
            _kumo(n["api_url"], "POST", "/api/admin/suspend/v1", body)
            done += 1
    return {"suspended": done}


def resume(node_id: int, suspension_id: str) -> None:
    _kumo(_node(node_id)["api_url"], "DELETE", "/api/admin/suspend/v1", {"id": suspension_id})


def bounce(node_id: int | None, provider: str, domain: str, tenant: str, reason: str) -> dict:
    """Сброс очереди: письма удаляются из KumoMTA с событием AdminBounce (в журнале — «не доставлено»)."""
    if not (provider or domain or tenant):
        raise DomainError("invalid", 422)
    total = 0
    for n in _targets(node_id):
        for d in _domains_for(provider, domain):
            body = {"reason": reason or "сброс из админки"}
            if d:
                body["domain"] = d
            if tenant:
                body["tenant"] = tenant
            _kumo(n["api_url"], "POST", "/api/admin/bounce/v1", body)
            total += 1
    return {"requests": total}
