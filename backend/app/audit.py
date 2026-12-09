from psycopg.types.json import Jsonb

from app.db import pool


def log_action(action: str, target: str = "", details: dict | None = None, *, ip: str = "",
               actor: str = "admin") -> None:
    """Журнал действий админов: каждое изменение в админке пишется сюда."""
    with pool.connection() as conn:
        conn.execute(
            "INSERT INTO admin_audit (actor, action, target, details, ip) VALUES (%s, %s, %s, %s, %s)",
            (actor, action, target, Jsonb(details or {}), ip),
        )


def recent(limit: int = 100) -> list[dict]:
    with pool.connection() as conn:
        return conn.execute(
            "SELECT id, actor, action, target, details, ip, created_at FROM admin_audit "
            "ORDER BY id DESC LIMIT %s", (limit,)).fetchall()
