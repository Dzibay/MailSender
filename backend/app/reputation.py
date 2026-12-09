"""Репутация (этап 6).

  • DNSBL: все рабочие IP и подтверждённые домены клиентов по основным спискам, раз в час.
    Попадание → критическая тревога, выход из списка → тревога закрывается.
  • PTR/FCrDNS — проверка в routing.check_ptr, здесь только тревога, если не сходится.
  • Inbox placement: свои ящики на Gmail, Mail.ru, Яндексе, Outlook. С каждого выхода (IP / внешний сервис)
    уходит тестовое письмо в каждый ящик, через 5–60 минут проверяем по IMAP: «Входящие», «Спам» или не дошло.
  • Google Postmaster Tools API: репутация доменов и IP, доля жалоб — раз в сутки (OAuth refresh token в настройках).
"""
import imaplib
import json
import logging
import re
import secrets
import urllib.error
import urllib.parse
import urllib.request

import dns.exception
import dns.resolver
from psycopg.types.json import Jsonb

from app import sending
from app.alerts import raise_alert, resolve_alert
from app.db import pool
from app.errors import DomainError
from app.routing import PROVIDERS, ip_exit
from app.settings_store import get_setting
from app.token_crypto import decrypt_secret, encrypt_secret

log = logging.getLogger("app.reputation")

IP_LISTS = ["zen.spamhaus.org", "b.barracudacentral.org", "bl.spamcop.net", "dnsbl-1.uceprotect.net",
            "psbl.surriel.com", "bl.mailspike.net"]
DOMAIN_LISTS = ["dbl.spamhaus.org", "multi.surbl.org", "multi.uribl.com"]
# Ответы «запрос отклонён» (публичный DNS-резолвер, превышен лимит) — это не попадание в список
REFUSED = {"127.255.255.252", "127.255.255.254", "127.255.255.255"}
REFUSED_DOMAIN = {"127.0.0.1"}   # SURBL / URIBL: запрос с публичного резолвера заблокирован

IMAP_HOSTS = {"google": "imap.gmail.com", "mailru": "imap.mail.ru", "yandex": "imap.yandex.ru",
              "outlook": "outlook.office365.com"}
PROVIDER_TITLES = {"google": "Gmail", "mailru": "Mail.ru", "yandex": "Яндекс", "outlook": "Outlook", "other": "другой"}


# ---------- DNSBL ----------

def _lookup(name: str) -> list[str]:
    try:
        return sorted(str(r) for r in dns.resolver.resolve(name, "A", lifetime=5))
    except (dns.resolver.NXDOMAIN, dns.resolver.NoAnswer):
        return []


def _txt(name: str) -> str:
    try:
        return " ".join(b.decode(errors="replace") for r in dns.resolver.resolve(name, "TXT", lifetime=5)
                        for b in r.strings)[:300]
    except dns.exception.DNSException:
        return ""


def check_target(target: str, kind: str) -> list[dict]:
    """Проверка одного IP или домена по всем спискам. Ошибка DNS — listed=None (не знаем)."""
    if kind == "ip":
        if ":" in target:
            return []   # IPv6 в DNSBL — отдельная история, у нас IPv4
        query_base = ".".join(reversed(target.split(".")))
        lists, refused = IP_LISTS, REFUSED
    else:
        query_base, lists, refused = target.lower().rstrip("."), DOMAIN_LISTS, REFUSED | REFUSED_DOMAIN
    out = []
    for lst in lists:
        name = f"{query_base}.{lst}"
        try:
            answers = _lookup(name)
        except dns.exception.DNSException as exc:
            out.append({"list": lst, "listed": None, "response": f"ошибка DNS: {type(exc).__name__}"})
            continue
        if not answers:
            out.append({"list": lst, "listed": False, "response": ""})
        elif set(answers) <= refused:
            out.append({"list": lst, "listed": None, "response": "запрос отклонён (нужен свой DNS-резолвер)"})
        else:
            out.append({"list": lst, "listed": True, "response": (", ".join(answers) + " " + _txt(name)).strip()})
    return out


def _targets() -> list[tuple[str, str]]:
    with pool.connection() as conn:
        ips = conn.execute("SELECT ip FROM ip_addresses WHERE status <> 'retired' ORDER BY id").fetchall()
        doms = conn.execute("SELECT lower(domain) AS domain FROM sending_domains WHERE status = 'verified' "
                            "ORDER BY id").fetchall()
    return [(r["ip"], "ip") for r in ips] + [(r["domain"], "domain") for r in doms]


def check_dnsbl() -> dict:
    """Расписание, раз в час (и кнопка в админке)."""
    if get_setting("dnsbl_enabled", "1") != "1":
        return {"checked": 0, "listed": 0}
    checked = listed = 0
    for target, kind in _targets():
        for r in check_target(target, kind):
            if r["listed"] is None:
                with pool.connection() as conn:   # не знаем — прежнее состояние не трогаем, пишем только ответ
                    conn.execute(
                        """INSERT INTO dnsbl_status (target, kind, list, listed, response) VALUES (%s, %s, %s, FALSE, %s)
                           ON CONFLICT (target, list) DO UPDATE SET response = EXCLUDED.response, checked_at = NOW()""",
                        (target, kind, r["list"], r["response"]))
                continue
            checked += 1
            with pool.connection() as conn:
                prev = conn.execute("SELECT listed FROM dnsbl_status WHERE target = %s AND list = %s",
                                    (target, r["list"])).fetchone()
                conn.execute(
                    """INSERT INTO dnsbl_status (target, kind, list, listed, response, listed_since)
                       VALUES (%s, %s, %s, %s, %s, CASE WHEN %s THEN NOW() END)
                       ON CONFLICT (target, list) DO UPDATE SET listed = EXCLUDED.listed, response = EXCLUDED.response,
                           checked_at = NOW(),
                           listed_since = CASE WHEN EXCLUDED.listed THEN COALESCE(dnsbl_status.listed_since, NOW()) END""",
                    (target, kind, r["list"], r["listed"], r["response"], r["listed"]))
            key = f"dnsbl:{target}:{r['list']}"
            if r["listed"]:
                listed += 1
                if not (prev and prev["listed"]):
                    what = "IP" if kind == "ip" else "Домен"
                    raise_alert("dnsbl", f"{what} {target} попал в {r['list']}: {r['response'][:200]}",
                                level="critical", dedupe_key=key)
            elif prev and prev["listed"]:
                resolve_alert(key)
    return {"checked": checked, "listed": listed}


def ptr_alerts() -> None:
    """Расписание, раз в сутки после проверки PTR: тревога по IP, у которых PTR/FCrDNS не сходится."""
    with pool.connection() as conn:
        rows = conn.execute("SELECT ip, ptr_ok FROM ip_addresses WHERE status IN ('warmup', 'active')").fetchall()
    for r in rows:
        key = f"ptr:{r['ip']}"
        if r["ptr_ok"] is False:
            raise_alert("ptr", f"У IP {r['ip']} PTR / FCrDNS не сходится — письма с него будут попадать в спам.",
                        level="warning", dedupe_key=key)
        elif r["ptr_ok"]:
            resolve_alert(key)


# ---------- Ящики для проверки попадания во «Входящие» ----------

def list_mailboxes() -> list[dict]:
    with pool.connection() as conn:
        rows = conn.execute(
            """SELECT id, provider, email, imap_host, imap_port, username, password_enc <> '' AS has_password, enabled,
                      last_check_at, last_check_ok, last_check_text FROM seed_mailboxes ORDER BY provider, id""").fetchall()
    return rows


def save_mailbox(mailbox_id: int | None, data: dict) -> dict:
    provider = data["provider"] if data["provider"] in (*PROVIDERS, "other") else "other"
    host = (data.get("imap_host") or IMAP_HOSTS.get(provider, "")).strip()
    if not host:
        raise DomainError("invalid", 422)
    fields = {"provider": provider, "email": data["email"].strip().lower(), "imap_host": host,
              "imap_port": int(data.get("imap_port") or 993), "username": (data.get("username") or "").strip(),
              "enabled": bool(data.get("enabled", True))}
    with pool.connection() as conn:
        if mailbox_id:
            sets = ", ".join(f"{k} = %({k})s" for k in fields)
            if data.get("password"):
                sets += ", password_enc = %(password_enc)s"
            row = conn.execute(f"UPDATE seed_mailboxes SET {sets} WHERE id = %(id)s RETURNING id",
                               {**fields, "password_enc": encrypt_secret(data.get("password") or ""),
                                "id": mailbox_id}).fetchone()
            if row is None:
                raise DomainError("not_found", 404)
        else:
            if conn.execute("SELECT 1 FROM seed_mailboxes WHERE email = %s", (fields["email"],)).fetchone():
                raise DomainError("already_exists", 409)
            row = conn.execute(
                """INSERT INTO seed_mailboxes (provider, email, imap_host, imap_port, username, enabled, password_enc)
                   VALUES (%(provider)s, %(email)s, %(imap_host)s, %(imap_port)s, %(username)s, %(enabled)s,
                           %(password_enc)s) RETURNING id""",
                {**fields, "password_enc": encrypt_secret(data.get("password") or "")}).fetchone()
    return {"id": row["id"]}


def delete_mailbox(mailbox_id: int) -> None:
    with pool.connection() as conn:
        if conn.execute("DELETE FROM seed_mailboxes WHERE id = %s", (mailbox_id,)).rowcount == 0:
            raise DomainError("not_found", 404)


def _mailbox(mailbox_id: int) -> dict:
    with pool.connection() as conn:
        row = conn.execute("SELECT * FROM seed_mailboxes WHERE id = %s", (mailbox_id,)).fetchone()
    if row is None:
        raise DomainError("not_found", 404)
    return row


def _connect(mb: dict) -> imaplib.IMAP4_SSL:
    imap = imaplib.IMAP4_SSL(mb["imap_host"], mb["imap_port"], timeout=20)
    imap.login(mb["username"] or mb["email"], decrypt_secret(mb["password_enc"]))
    return imap


_LIST_RE = re.compile(r'\((?P<flags>[^)]*)\) "(?P<sep>[^"]*)" (?P<name>.+)')


def _folders(imap: imaplib.IMAP4_SSL) -> tuple[str, str]:
    """INBOX и папка «Спам»: по флагу \\Junk (RFC 6154), иначе по известным именам."""
    junk = ""
    _, data = imap.list()
    names = []
    for raw in data or []:
        line = raw.decode(errors="replace") if isinstance(raw, bytes) else str(raw)
        m = _LIST_RE.match(line)
        if not m:
            continue
        name = m.group("name").strip()
        names.append(name)
        if "\\junk" in m.group("flags").lower() or "\\spam" in m.group("flags").lower():
            junk = name
    if not junk:
        for name in names:
            plain = name.strip('"').lower()
            # «Спам» в modified UTF-7 — &BCEEPwQwBDw-
            if plain.endswith(("spam", "junk", "&bceepwqwbdw-", "junk e-mail", "bulk mail")):
                junk = name
                break
    return "INBOX", junk


def check_mailbox(mailbox_id: int) -> dict:
    """Кнопка «Проверить вход»: логин по IMAP и поиск папки «Спам»."""
    mb = _mailbox(mailbox_id)
    try:
        imap = _connect(mb)
        try:
            inbox, junk = _folders(imap)
        finally:
            imap.logout()
        ok, text = True, f"вход выполнен, папка спама: {junk or 'не найдена'}"
    except (imaplib.IMAP4.error, OSError) as exc:
        ok, text = False, str(exc)[:300] or type(exc).__name__
    with pool.connection() as conn:
        conn.execute("UPDATE seed_mailboxes SET last_check_at = NOW(), last_check_ok = %s, last_check_text = %s "
                     "WHERE id = %s", (ok, text, mailbox_id))
    return {"ok": ok, "text": text}


# ---------- Inbox placement ----------

def _live_exits() -> list[str]:
    with pool.connection() as conn:
        ips = conn.execute("SELECT ip FROM ip_addresses WHERE status IN ('warmup', 'active') ORDER BY id").fetchall()
        ext = conn.execute("SELECT name FROM external_routes WHERE enabled ORDER BY priority, id").fetchall()
    return [ip_exit(r["ip"]) for r in ips] + ["ext-" + r["name"] for r in ext]


def run_placement(force: bool = False) -> dict:
    """Расписание, раз в час: если пора (placement_interval_hours) — тестовые письма с каждого выхода в каждый ящик.
    Письма уходят от имени служебной организации (system_org_id / system_from_email)."""
    try:
        interval = float(get_setting("placement_interval_hours", "12"))
    except ValueError:
        interval = 12
    if not force and interval <= 0:
        return {"sent": 0, "reason": "off"}
    org_id, from_email = get_setting("system_org_id").strip(), get_setting("system_from_email").strip()
    if not org_id.isdigit() or "@" not in from_email:
        return {"sent": 0, "reason": "no_system_mail"}
    with pool.connection() as conn:
        boxes = conn.execute("SELECT id, email, provider FROM seed_mailboxes WHERE enabled ORDER BY id").fetchall()
        last = conn.execute("SELECT MAX(sent_at) > NOW() - make_interval(mins => %s) AS recent FROM placement_tests",
                            (int(interval * 60),)).fetchone()
    if not boxes:
        return {"sent": 0, "reason": "no_mailboxes"}
    if not force and last and last["recent"]:
        return {"sent": 0, "reason": "not_yet"}
    sent = 0
    for exit_name in _live_exits():
        for b in boxes:
            token = secrets.token_hex(4).upper()
            payload = {
                "stream": "transactional", "from": {"email": from_email, "name": "Почтарь"},
                "to": [{"email": b["email"], "name": ""}],
                "subject": f"Сводка за неделю · {token}",
                "text": ("Здравствуйте!\n\nЭто регулярная проверка доставки писем. Ничего делать не нужно.\n\n"
                         f"Номер проверки: {token}.\n\n— Почтарь"),
                "html": ("<p>Здравствуйте!</p><p>Это регулярная проверка доставки писем. Ничего делать не нужно.</p>"
                         f"<p>Номер проверки: {token}.</p><p>— Почтарь</p>"),
                "tags": ["placement"], "metadata": {"placement": token, "exit": exit_name},
            }
            try:
                res = sending.send_message({"org_id": int(org_id), "stream": "transactional", "allowed_domains": []},
                                           payload, source="test", exit_name=exit_name)
                message_id, result = res[0]["id"], "pending"
            except DomainError as exc:
                message_id, result = "", "error"
                log.warning("placement %s → %s: %s", exit_name, b["email"], exc.code)
            with pool.connection() as conn:
                conn.execute(
                    """INSERT INTO placement_tests (token, exit, mailbox_id, message_id, result, folder)
                       VALUES (%s, %s, %s, %s, %s, %s)""",
                    (token, exit_name, b["id"], message_id, result, "" if result == "pending" else "не отправлено"))
            sent += result == "pending"
    return {"sent": sent}


def check_placement() -> dict:
    """Расписание, раз в 5 минут: ищем тестовые письма в ящиках по метке в теме."""
    with pool.connection() as conn:
        pending = conn.execute(
            """SELECT t.id, t.token, t.exit, t.mailbox_id, t.sent_at < NOW() - INTERVAL '60 minutes' AS expired
               FROM placement_tests t WHERE t.result = 'pending' AND t.sent_at < NOW() - INTERVAL '3 minutes'
               ORDER BY t.mailbox_id, t.id""").fetchall()
    by_box: dict[int, list[dict]] = {}
    for t in pending:
        by_box.setdefault(t["mailbox_id"], []).append(t)
    found = 0
    for box_id, tests in by_box.items():
        try:
            mb = _mailbox(box_id)
            imap = _connect(mb)
        except (DomainError, imaplib.IMAP4.error, OSError) as exc:
            log.warning("placement: ящик %s недоступен: %s", box_id, exc)
            _expire(t for t in tests if t["expired"])
            continue
        try:
            inbox, junk = _folders(imap)
            for t in tests:
                where = ""
                for folder, label in ((inbox, "inbox"), (junk, "spam")):
                    if not folder or not _find_and_delete(imap, folder, t["token"]):
                        continue
                    where = label
                    break
                if where:
                    found += 1
                    with pool.connection() as conn:
                        conn.execute("UPDATE placement_tests SET result = %s, folder = %s, checked_at = NOW() "
                                     "WHERE id = %s", (where, junk if where == "spam" else "INBOX", t["id"]))
                elif t["expired"]:
                    _expire([t])
        finally:
            try:
                imap.logout()
            except (imaplib.IMAP4.error, OSError):
                pass
    if pending:
        placement_alerts()
    return {"pending": len(pending), "found": found}


def _expire(tests) -> None:
    ids = [t["id"] for t in tests]
    if ids:
        with pool.connection() as conn:
            conn.execute("UPDATE placement_tests SET result = 'missing', checked_at = NOW() WHERE id = ANY(%s)", (ids,))


def _find_and_delete(imap: imaplib.IMAP4_SSL, folder: str, token: str) -> bool:
    typ, _ = imap.select(folder)
    if typ != "OK":
        return False
    typ, data = imap.search(None, "SUBJECT", f'"{token}"')
    nums = (data[0] or b"").split() if typ == "OK" and data else []
    if not nums:
        return False
    for n in nums:   # проверочные письма не копим в ящике
        imap.store(n, "+FLAGS", "\\Deleted")
    imap.expunge()
    return True


def placement_alerts() -> None:
    """Два последних теста выход × ящик не во «Входящих» → тревога; снова во «Входящих» → тревога закрыта."""
    with pool.connection() as conn:
        rows = conn.execute(
            """SELECT exit, mailbox_id, email, provider, ARRAY_AGG(result ORDER BY sent_at DESC) AS results
               FROM (SELECT t.*, b.email, b.provider, ROW_NUMBER() OVER (PARTITION BY t.exit, t.mailbox_id
                                                                         ORDER BY t.sent_at DESC) AS rn
                     FROM placement_tests t JOIN seed_mailboxes b ON b.id = t.mailbox_id
                     WHERE t.result IN ('inbox', 'spam', 'missing')) x
               WHERE rn <= 2 GROUP BY exit, mailbox_id, email, provider""").fetchall()
    for r in rows:
        key = f"placement:{r['exit']}:{r['mailbox_id']}"
        res = r["results"]
        if res[0] == "inbox":
            resolve_alert(key)
        elif len(res) == 2 and "inbox" not in res:
            what = "в спаме" if res[0] == "spam" else "не доходят"
            raise_alert("placement", f"Письма с выхода {r['exit']} {what} у {PROVIDER_TITLES.get(r['provider'], '')} "
                                     f"({r['email']}) — два теста подряд.", level="warning", dedupe_key=key)


def placement_summary() -> dict:
    with pool.connection() as conn:
        matrix = conn.execute(
            """SELECT t.exit, b.provider,
                      COUNT(*) FILTER (WHERE t.result = 'inbox')::int AS inbox,
                      COUNT(*) FILTER (WHERE t.result = 'spam')::int AS spam,
                      COUNT(*) FILTER (WHERE t.result = 'missing')::int AS missing,
                      (ARRAY_AGG(t.result ORDER BY t.sent_at DESC))[1] AS last
               FROM placement_tests t JOIN seed_mailboxes b ON b.id = t.mailbox_id
               WHERE t.sent_at > NOW() - INTERVAL '7 days' AND t.result <> 'error'
               GROUP BY 1, 2 ORDER BY 1, 2""").fetchall()
        recent = conn.execute(
            """SELECT t.id, t.token, t.exit, t.message_id, t.result, t.folder, t.sent_at, t.checked_at, b.email,
                      b.provider FROM placement_tests t LEFT JOIN seed_mailboxes b ON b.id = t.mailbox_id
               ORDER BY t.id DESC LIMIT 60""").fetchall()
    return {"matrix": matrix, "recent": recent}


# ---------- Google Postmaster Tools ----------

def _http_json(url: str, *, data: dict | None = None, token: str = "") -> dict:
    body = urllib.parse.urlencode(data).encode() if data is not None else None
    req = urllib.request.Request(url, data=body)
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    with urllib.request.urlopen(req, timeout=20) as resp:  # noqa: S310 — адреса Google фиксированы
        return json.loads(resp.read().decode())


def google_configured() -> bool:
    return bool(get_setting("gpt_client_id") and get_setting("gpt_client_secret") and get_setting("gpt_refresh_token"))


def fetch_google_postmaster() -> dict:
    """Расписание, раз в сутки. Домены берутся из Postmaster Tools (их подтверждают там же)."""
    if not google_configured():
        return {"ok": False, "reason": "not_configured"}
    try:
        tok = _http_json("https://oauth2.googleapis.com/token", data={
            "client_id": get_setting("gpt_client_id"), "client_secret": decrypt_secret(get_setting("gpt_client_secret")),
            "refresh_token": decrypt_secret(get_setting("gpt_refresh_token")), "grant_type": "refresh_token"})
        token = tok["access_token"]
        base = "https://gmailpostmastertools.googleapis.com/v1"
        domains = [d["name"].split("/", 1)[1] for d in _http_json(f"{base}/domains", token=token).get("domains", [])]
    except (urllib.error.URLError, KeyError, ValueError, TimeoutError) as exc:
        raise_alert("postmaster", f"Google Postmaster: не удалось получить данные ({exc}).", level="warning",
                    dedupe_key="postmaster:google")
        return {"ok": False, "reason": str(exc)[:200]}
    resolve_alert("postmaster:google")
    saved = 0
    for d in domains:
        try:
            stats = _http_json(f"{base}/domains/{urllib.parse.quote(d)}/trafficStats?pageSize=14",
                               token=token).get("trafficStats", [])
        except (urllib.error.URLError, ValueError, TimeoutError) as exc:
            log.warning("postmaster %s: %s", d, exc)
            continue
        for s in stats:
            day = s.get("name", "").rsplit("/", 1)[-1]
            if not re.fullmatch(r"\d{8}", day):
                continue
            with pool.connection() as conn:
                conn.execute(
                    """INSERT INTO postmaster_stats (provider, domain, day, data) VALUES ('google', %s, %s, %s)
                       ON CONFLICT (provider, domain, day) DO UPDATE SET data = EXCLUDED.data, fetched_at = NOW()""",
                    (d, f"{day[:4]}-{day[4:6]}-{day[6:]}", Jsonb(s)))
            saved += 1
        if stats:
            latest = max(stats, key=lambda s: s.get("name", ""))
            rep, spam = latest.get("domainReputation", ""), float(latest.get("userReportedSpamRatio") or 0)
            key = f"postmaster:google:{d}"
            if rep in ("LOW", "BAD") or spam > 0.003:
                raise_alert("postmaster", f"Gmail: у домена {d} репутация {rep or '—'}, жалобы {spam * 100:.2f}%.",
                            level="critical" if rep == "BAD" or spam > 0.005 else "warning", dedupe_key=key)
            else:
                resolve_alert(key)
    return {"ok": True, "domains": len(domains), "saved": saved}


# ---------- Страница «Репутация» ----------

def overview() -> dict:
    with pool.connection() as conn:
        ips = conn.execute(
            """SELECT a.id, a.ip, a.ptr_name, a.status, a.ptr_ok, a.ptr_checked_at, p.name AS pool
               FROM ip_addresses a LEFT JOIN ip_pools p ON p.id = a.pool_id
               WHERE a.status <> 'retired' ORDER BY a.id""").fetchall()
        doms = conn.execute(
            """SELECT d.id, lower(d.domain) AS domain, o.name AS org_name FROM sending_domains d
               JOIN organizations o ON o.id = d.org_id WHERE d.status = 'verified' ORDER BY d.domain""").fetchall()
        bl = conn.execute("SELECT * FROM dnsbl_status ORDER BY target, list").fetchall()
        gpt = conn.execute(
            """SELECT DISTINCT ON (domain) domain, day, data FROM postmaster_stats WHERE provider = 'google'
               ORDER BY domain, day DESC""").fetchall()
    by_target: dict[str, list] = {}
    for r in bl:
        by_target.setdefault(r["target"], []).append(r)
    google = [{"domain": g["domain"], "day": g["day"], "reputation": g["data"].get("domainReputation", ""),
               "spam_ratio": g["data"].get("userReportedSpamRatio"),
               "ip_reputations": g["data"].get("ipReputations", []),
               "dkim": g["data"].get("dkimSuccessRatio"), "spf": g["data"].get("spfSuccessRatio"),
               "dmarc": g["data"].get("dmarcSuccessRatio")} for g in gpt]
    return {
        "ips": [{**a, "dnsbl": by_target.get(a["ip"], [])} for a in ips],
        "domains": [{**d, "dnsbl": by_target.get(d["domain"], [])} for d in doms],
        "ip_lists": IP_LISTS, "domain_lists": DOMAIN_LISTS,
        "mailboxes": list_mailboxes(), "placement": placement_summary(),
        "google": google, "google_configured": google_configured(),
        "providers": list(PROVIDERS), "imap_hosts": IMAP_HOSTS,
    }
