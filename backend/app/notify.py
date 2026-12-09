"""Отправка в Telegram без бота-сервиса: только sendMessage через Cloudflare-релей."""
import json
import logging
import urllib.error
import urllib.request

from app.config import settings
from app.db import pool

log = logging.getLogger("app.notify")
# Cloudflare Bot Fight Mode режет Python-urllib (403 / 1010) — представляемся браузером
_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0 Safari/537.36"


def _api_base() -> str:
    return (settings.telegram_api_base or "https://api.telegram.org").strip().rstrip("/")


def telegram_api(method: str, payload: dict | None = None) -> dict:
    token = settings.telegram_bot_token.strip()
    if not token:
        return {"ok": False, "description": "disabled"}
    req = urllib.request.Request(
        f"{_api_base()}/bot{token}/{method}",
        data=json.dumps(payload or {}).encode(),
        headers={"Content-Type": "application/json", "User-Agent": _UA},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return json.loads(resp.read().decode())
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode(errors="replace")[:400]
        log.warning("Telegram %s HTTP %s: %s", method, exc.code, detail)
        return {"ok": False, "description": detail}
    except Exception as exc:  # сеть / DNS / таймаут
        log.warning("Telegram %s: %s", method, exc)
        return {"ok": False, "description": str(exc)}


def enabled_chat_ids() -> list[str]:
    with pool.connection() as conn:
        rows = conn.execute("SELECT chat_id FROM telegram_recipients WHERE enabled").fetchall()
    ids = [r["chat_id"] for r in rows]
    return ids or [c.strip() for c in settings.telegram_chat_ids.split(",") if c.strip()]


def send_to_admins(text: str) -> bool:
    """True — хотя бы одному получателю дошло."""
    ok = False
    for chat_id in enabled_chat_ids():
        res = telegram_api("sendMessage", {"chat_id": chat_id, "text": text, "parse_mode": "HTML",
                                           "disable_web_page_preview": True})
        ok = ok or bool(res.get("ok"))
    return ok
