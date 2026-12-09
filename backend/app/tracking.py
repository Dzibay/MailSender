"""Открытия и клики (по желанию клиента: track.opens / track.clicks в запросе отправки).

Открытие — невидимая картинка /api/o/<токен>, клик — переход через /api/c/<токен>.
Токен подписан HMAC: подделать переход на чужой адрес нельзя. Ссылку отписки не трогаем.
Открытия в первые 2 минуты после передачи письма считаем автоматическими (прокси почтовых
сервисов скачивают картинки сами) — для выбора времени отправки они не учитываются.
"""
import base64
import hashlib
import hmac
import re

from app import stats, webhooks
from app.config import settings
from app.db import pool
from app.errors import DomainError

PIXEL = base64.b64decode("R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7")
_HREF = re.compile(r"""(<a\b[^>]*?\bhref\s*=\s*)(["'])(https?://[^"']+)\2""", re.I)
AUTO_OPEN_SECONDS = 120


def _key() -> bytes:
    base = settings.token_encrypt_secret or settings.admin_password or "pochtar"
    return hashlib.sha256(b"pochtar-track:" + base.encode()).digest()


def _sig(*parts: str) -> str:
    return hmac.new(_key(), "\x00".join(parts).encode(), hashlib.sha256).hexdigest()[:16]


def _b64(s: str) -> str:
    return base64.urlsafe_b64encode(s.encode()).decode().rstrip("=")


def _unb64(s: str) -> str:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4)).decode()


def open_url(public_id: str) -> str:
    raw = public_id.removeprefix("msg_")
    return f"{settings.base_url}/api/o/{raw}.{_sig('o', raw)}.gif"


def click_url(public_id: str, url: str) -> str:
    raw = public_id.removeprefix("msg_")
    return f"{settings.base_url}/api/c/{raw}.{_b64(url)}.{_sig('c', raw, url)}"


def rewrite(html: str, public_id: str, *, opens: bool, clicks: bool, skip: tuple[str, ...] = ()) -> str:
    if not html:
        return html
    if clicks:
        def sub(m: re.Match) -> str:
            url = m.group(3)
            if "/api/u/" in url or any(s and url.startswith(s) for s in skip):
                return m.group(0)   # отписку не оборачиваем: её проверяют почтовые сервисы
            return f"{m.group(1)}{m.group(2)}{click_url(public_id, html_unescape(url))}{m.group(2)}"
        html = _HREF.sub(sub, html)
    if opens:
        pixel = f'<img src="{open_url(public_id)}" width="1" height="1" alt="" style="display:none;border:0">'
        idx = html.lower().rfind("</body>")
        html = html[:idx] + pixel + html[idx:] if idx >= 0 else html + pixel
    return html


def html_unescape(url: str) -> str:
    return url.replace("&amp;", "&")


def parse_open(token: str) -> str:
    raw, _, sig = token.removesuffix(".gif").partition(".")
    if not raw or not hmac.compare_digest(sig, _sig("o", raw)):
        raise DomainError("not_found", 404)
    return "msg_" + raw


def parse_click(token: str) -> tuple[str, str]:
    try:
        raw, enc, sig = token.split(".", 2)
        url = _unb64(enc)
    except (ValueError, UnicodeDecodeError):
        raise DomainError("not_found", 404) from None
    if not url.startswith(("http://", "https://")) or not hmac.compare_digest(sig, _sig("c", raw, url)):
        raise DomainError("not_found", 404)
    return "msg_" + raw, url


def record(public_id: str, kind: str, *, url: str = "", ua: str = "", ip: str = "") -> None:
    """kind: opened | clicked. Первое открытие/клик письма — в статистику и вебхуки."""
    with pool.connection() as conn, conn.transaction():
        msg = conn.execute(
            """SELECT id, public_id, org_id, stream, to_email, tags, metadata, opened_at, clicked_at, injected_at,
                      (injected_at IS NOT NULL AND NOW() - injected_at < make_interval(secs => %s)) AS early
               FROM messages WHERE public_id = %s FOR UPDATE""", (AUTO_OPEN_SECONDS, public_id)).fetchone()
        if msg is None:
            return
        auto = kind == "opened" and bool(msg["early"])
        from psycopg.types.json import Jsonb  # noqa: PLC0415
        conn.execute("INSERT INTO message_events (message_id, org_id, type, details) VALUES (%s, %s, %s, %s)",
                     (msg["id"], msg["org_id"], kind,
                      Jsonb({"url": url[:500], "ua": ua[:200], "ip": ip[:64], "auto": auto})))
        first_open = msg["opened_at"] is None
        first_click = kind == "clicked" and msg["clicked_at"] is None
        conn.execute("""UPDATE messages SET opened_at = COALESCE(opened_at, NOW()),
                            clicked_at = CASE WHEN %s THEN COALESCE(clicked_at, NOW()) ELSE clicked_at END
                        WHERE id = %s""", (kind == "clicked", msg["id"]))
        if first_open:
            stats.bump(conn, msg["org_id"], msg["stream"], "opened")
            webhooks.emit(conn, msg["org_id"], "opened", msg)
        if first_click:
            stats.bump(conn, msg["org_id"], msg["stream"], "clicked")
            webhooks.emit(conn, msg["org_id"], "clicked", msg, extra={"url": url[:500]})
