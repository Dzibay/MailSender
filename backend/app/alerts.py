"""Тревоги: пишутся в таблицу alerts (журнал в админке), воркер раз в 30 с рассылает новые в Telegram.
dedupe_key не даёт заспамить: пока тревога с тем же ключом открыта, новая не создаётся."""
import html

from app.db import pool
from app.notify import send_to_admins

_ICONS = {"info": "ℹ️", "warning": "⚠️", "critical": "🚨"}


def raise_alert(kind: str, text: str, *, level: str = "warning", dedupe_key: str = "") -> int | None:
    with pool.connection() as conn:
        row = conn.execute(
            """INSERT INTO alerts (level, kind, dedupe_key, text) VALUES (%s, %s, %s, %s)
               ON CONFLICT DO NOTHING RETURNING id""",
            (level, kind, dedupe_key, text),
        ).fetchone()
    return row["id"] if row else None


def resolve_alert(dedupe_key: str) -> None:
    with pool.connection() as conn:
        conn.execute("UPDATE alerts SET resolved_at = NOW() WHERE dedupe_key = %s AND resolved_at IS NULL",
                     (dedupe_key,))


def send_pending() -> None:
    """Задача расписания воркера. Неотправленное (Telegram недоступен) повторится в следующий раз."""
    with pool.connection() as conn:
        rows = conn.execute(
            "SELECT id, level, kind, text FROM alerts WHERE sent_at IS NULL "
            "AND created_at > NOW() - INTERVAL '1 day' ORDER BY id LIMIT 20").fetchall()
    for row in rows:
        text = f"{_ICONS.get(row['level'], '')} <b>{html.escape(row['kind'])}</b>\n{html.escape(row['text'])}"
        if send_to_admins(text):
            with pool.connection() as conn:
                conn.execute("UPDATE alerts SET sent_at = NOW() WHERE id = %s", (row["id"],))
