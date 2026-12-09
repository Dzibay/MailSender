"""Проверка массовой рассылки перед отправкой (preflight).

Что проверяем: есть ли отписка, битые ссылки, ссылки на домены из чёрных списков (DBL/SURBL/URIBL),
вес письма, доля картинок, оценка rspamd (если подключён). Плохо — письмо не уходит.
Результат кэшируется по содержимому: одна рассылка на 10 000 адресов проверяется один раз.
"""
import hashlib
import html as html_lib
import json
import logging
import re
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlsplit

from psycopg.types.json import Jsonb

from app.db import pool
from app.settings_store import get_setting

log = logging.getLogger("app.preflight")

UNSUB_PLACEHOLDER = "{{unsubscribe_url}}"
_HREF_RE = re.compile(r"""href\s*=\s*["']?(https?://[^"'\s>]+)""", re.I)
_URL_RE = re.compile(r"https?://[^\s<>\"')]+", re.I)
_IMG_RE = re.compile(r"<img\b", re.I)
_TAG_RE = re.compile(r"<(script|style)\b.*?</\1>|<[^>]+>", re.I | re.S)
_UNSUB_WORDS = re.compile(r"unsubscribe|opt[\s-]?out|отпис|отказаться от рассыл", re.I)
GMAIL_CLIP_KB = 102

# кэш проверок ссылок и доменов внутри процесса: рассылка с персонализацией даёт разные тела,
# но ссылки в них одни и те же
_cache: dict[str, tuple[float, object]] = {}
_cache_lock = threading.Lock()
_TTL = 3600.0


def _cached(key: str, fn):
    now = time.monotonic()
    with _cache_lock:
        hit = _cache.get(key)
        if hit and now - hit[0] < _TTL:
            return hit[1]
    value = fn()
    with _cache_lock:
        if len(_cache) > 20000:
            _cache.clear()
        _cache[key] = (now, value)
    return value


def _int(key: str, default: int) -> int:
    try:
        return int(float(get_setting(key, str(default)) or default))
    except ValueError:
        return default


def _visible_text(html: str) -> str:
    return " ".join(html_lib.unescape(_TAG_RE.sub(" ", html)).split())


def _links(html: str, text: str) -> list[str]:
    found = _HREF_RE.findall(html) + _URL_RE.findall(text)
    out = []
    for url in found:
        url = html_lib.unescape(url).rstrip(".,;")
        if "{{" in url or url in out:
            continue
        out.append(url)
    return out[:30]


def _check_url(url: str) -> str:
    """'' — ссылка открывается, иначе короткая причина."""
    def probe() -> str:
        for method in ("HEAD", "GET"):
            req = urllib.request.Request(url, method=method, headers={"User-Agent": "Mozilla/5.0 (pochtar preflight)"})
            try:
                with urllib.request.urlopen(req, timeout=6) as resp:  # noqa: S310 — проверяем ссылку из письма
                    if resp.status < 400:
                        return ""
            except urllib.error.HTTPError as exc:
                if method == "HEAD" and exc.code in (403, 405, 501):
                    continue   # HEAD не поддерживают — пробуем GET
                return f"HTTP {exc.code}"
            except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
                return str(getattr(exc, "reason", exc))[:80]
        return "не открывается"
    return _cached("url:" + url, probe)


def _registrable(host: str) -> str:
    parts = host.lower().strip(".").split(".")
    if len(parts) >= 3 and parts[-2] in ("com", "net", "org", "co", "msk", "spb") and len(parts[-1]) == 2:
        return ".".join(parts[-3:])
    return ".".join(parts[-2:])


def _domain_listed(domain: str) -> str:
    """Имя списка, где домен числится, или ''."""
    from app import reputation  # noqa: PLC0415

    def probe() -> str:
        for r in reputation.check_target(domain, "domain"):
            if r.get("listed"):
                return r["list"]
        return ""
    return _cached("dbl:" + domain, probe)


def _rspamd(raw: bytes) -> dict | None:
    url = get_setting("rspamd_url").strip()
    if not url or not raw:
        return None
    req = urllib.request.Request(url.rstrip("/") + "/checkv2", data=raw, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:  # noqa: S310 — адрес из настроек админки
            data = json.loads(resp.read() or b"{}")
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        log.warning("rspamd недоступен: %s", exc)
        return None
    return {"score": float(data.get("score") or 0), "action": str(data.get("action") or ""),
            "symbols": sorted(data.get("symbols") or {}, key=lambda s: -abs((data["symbols"][s] or {}).get("score", 0)))[:8]}


def analyze(*, subject: str, html: str, text: str, raw: bytes = b"", size: int = 0,
            has_unsubscribe: bool = False) -> dict:
    """Чистая проверка содержимого. has_unsubscribe — клиент сам передал ссылку отписки (unsubscribe_url)."""
    problems: list[dict] = []

    def add(code: str, msg: str, *, fatal: bool = False, penalty: int = 0) -> None:
        problems.append({"code": code, "text": msg, "fatal": fatal, "penalty": penalty})

    body = html or text
    visible = _visible_text(html) if html else text
    if not (has_unsubscribe or UNSUB_PLACEHOLDER in body or _UNSUB_WORDS.search(visible)
            or _UNSUB_WORDS.search(body)):
        add("no_unsubscribe", "В письме нет ссылки «Отписаться». Добавьте {{unsubscribe_url}} — подставим свою.",
            fatal=True)

    if not subject.strip():
        add("no_subject", "Пустая тема письма.", penalty=10)

    kb = (size or len(raw) or len(body.encode())) // 1024
    if kb > _int("preflight_max_kb", 500):
        add("too_heavy", f"Письмо весит {kb} КБ — слишком много для рассылки.", fatal=True)
    elif html and len(html.encode()) // 1024 > GMAIL_CLIP_KB:
        add("gmail_clip", f"HTML больше {GMAIL_CLIP_KB} КБ — Gmail обрежет письмо и спрячет отписку.", penalty=15)

    images = len(_IMG_RE.findall(html or ""))
    if images and len(visible) < 200 * images:
        add("image_heavy", f"Мало текста на {images} картин(ок) — так выглядит спам. Нужно больше текста.",
            penalty=15 if len(visible) >= 50 else 25)

    links = _links(html or "", text or "")
    if links:
        with ThreadPoolExecutor(max_workers=6) as ex:
            url_results = list(ex.map(_check_url, links[:15]))
        broken = [(u, r) for u, r in zip(links[:15], url_results) if r]
        for url, reason in broken[:5]:
            add("broken_link", f"Ссылка не открывается ({reason}): {url[:120]}", penalty=10)
        domains = sorted({_registrable(urlsplit(u).hostname or "") for u in links if urlsplit(u).hostname})
        with ThreadPoolExecutor(max_workers=4) as ex:
            listed = list(ex.map(_domain_listed, domains[:10]))
        for domain, lst in zip(domains[:10], listed):
            if lst:
                add("listed_domain", f"Домен {domain} в чёрном списке {lst} — письма с ним уйдут в спам.", fatal=True)

    spam = _rspamd(raw)
    if spam:
        reject = float(get_setting("rspamd_reject_score", "10") or 10)
        if spam["action"] == "reject" or spam["score"] >= reject:
            add("rspamd", f"Спам-фильтр: {spam['score']:.1f} баллов ({', '.join(spam['symbols'][:5])}).", fatal=True)
        elif spam["score"] >= reject / 2:
            add("rspamd", f"Спам-фильтр насторожился: {spam['score']:.1f} баллов.", penalty=int(spam["score"] * 3))

    score = max(0, 100 - sum(p["penalty"] for p in problems))
    ok = not any(p["fatal"] for p in problems) and score >= _int("preflight_min_score", 50)
    return {"ok": ok, "score": score, "problems": problems, "rspamd": spam}


def content_hash(org_id: int, subject: str, body: str) -> str:
    return hashlib.sha256(f"{org_id}\x00{subject}\x00{body}".encode()).hexdigest()


def check(org_id: int, *, subject: str, html: str, text: str, raw: bytes = b"", size: int = 0,
          has_unsubscribe: bool = False) -> dict:
    """С кэшем на сутки по содержимому. Выключено в настройках — всегда ok."""
    if get_setting("preflight_enabled", "1") != "1":
        return {"ok": True, "score": 100, "problems": [], "skipped": True}
    key = content_hash(org_id, subject, (html or "") + "\x00" + (text or "") + ("\x00u" if has_unsubscribe else ""))
    with pool.connection() as conn:
        row = conn.execute(
            "SELECT ok, score, problems FROM preflight_checks WHERE hash = %s AND created_at > NOW() - INTERVAL '1 day'",
            (key,)).fetchone()
    if row:
        return {"ok": row["ok"], "score": row["score"], "problems": row["problems"], "cached": True}
    res = analyze(subject=subject, html=html, text=text, raw=raw, size=size, has_unsubscribe=has_unsubscribe)
    with pool.connection() as conn:
        conn.execute(
            """INSERT INTO preflight_checks (hash, org_id, subject, ok, score, problems) VALUES (%s, %s, %s, %s, %s, %s)
               ON CONFLICT (hash) DO UPDATE SET ok = EXCLUDED.ok, score = EXCLUDED.score,
                   problems = EXCLUDED.problems, created_at = NOW()""",
            (key, org_id, subject[:300], res["ok"], res["score"], Jsonb(res["problems"])))
    return res


def recent(org_id: int | None = None, limit: int = 50) -> list[dict]:
    with pool.connection() as conn:
        return conn.execute(
            """SELECT p.hash, p.org_id, o.name AS org_name, p.subject, p.ok, p.score, p.problems, p.created_at
               FROM preflight_checks p JOIN organizations o ON o.id = p.org_id
               WHERE (%(org)s::bigint IS NULL OR p.org_id = %(org)s)
               ORDER BY p.created_at DESC LIMIT %(limit)s""", {"org": org_id, "limit": min(limit, 200)}).fetchall()


def purge_old() -> None:
    with pool.connection() as conn:
        conn.execute("DELETE FROM preflight_checks WHERE created_at < NOW() - INTERVAL '30 days'")


# ---------- Письмо по SMTP: разбор сырого MIME ----------

def parse_raw(raw: bytes) -> dict:
    from email import message_from_bytes, policy  # noqa: PLC0415
    msg = message_from_bytes(raw, policy=policy.default)
    html = text = ""
    for part in msg.walk():
        if part.is_multipart() or part.get_content_disposition() == "attachment":
            continue
        try:
            content = part.get_content()
        except (LookupError, ValueError):
            continue
        if not isinstance(content, str):
            continue
        if part.get_content_type() == "text/html" and not html:
            html = content
        elif part.get_content_type() == "text/plain" and not text:
            text = content
    return {"subject": str(msg.get("Subject") or ""), "html": html, "text": text,
            "has_unsubscribe": bool(msg.get("List-Unsubscribe"))}
