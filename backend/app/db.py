import logging
import time
from pathlib import Path

from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from app.config import settings

log = logging.getLogger("app.db")
# каждая задача воркера держит соединение → max_size ≥ WORKER_CONCURRENCY + 3
pool = ConnectionPool(settings.dsn, min_size=1, max_size=max(10, settings.worker_concurrency + 4),
                      open=False, kwargs={"row_factory": dict_row})

_INIT_SQL = (
    Path(__file__).resolve().parent.parent / "database" / "init.sql",   # в контейнере
    Path(__file__).resolve().parents[2] / "database" / "init.sql",      # локально
)


def ensure_schema(retries: int = 10, delay: float = 2.0) -> None:
    sql = next((p.read_text(encoding="utf-8") for p in _INIT_SQL if p.exists()), None)
    if sql is None:
        raise RuntimeError("database/init.sql не найден")
    last: Exception | None = None
    for attempt in range(1, retries + 1):
        try:
            pool.open()
            with pool.connection() as conn:
                conn.execute(sql)
            log.info("Схема БД готова")
            return
        except Exception as exc:  # noqa: BLE001 — ждём postgres
            last = exc
            log.warning("БД недоступна (%d/%d): %s", attempt, retries, exc)
            time.sleep(delay)
    raise RuntimeError(f"Не удалось подключиться к БД: {last}")
