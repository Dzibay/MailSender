from psycopg.types.json import Jsonb

from app.db import pool

NON_RETRYABLE = frozenset({"invalid", "unauthorized", "not_found", "unknown_kind"})
STALE_AFTER = 300


def enqueue(kind: str, payload: dict | None = None, *, org_id: int | None = None,
            priority: int = 5, dedupe_key: str | None = None, max_attempts: int = 5) -> int | None:
    with pool.connection() as conn:
        row = conn.execute(
            """INSERT INTO jobs (kind, payload, org_id, priority, dedupe_key, max_attempts)
               VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING RETURNING id""",
            (kind, Jsonb(payload or {}), org_id, priority, dedupe_key, max_attempts),
        ).fetchone()
    return row["id"] if row else None


def claim(worker_id: str) -> dict | None:
    with pool.connection() as conn:
        return conn.execute(
            """UPDATE jobs SET status = 'running', attempts = attempts + 1, locked_by = %s,
                      heartbeat_at = NOW(), started_at = COALESCE(started_at, NOW()), error_code = '', error = ''
               WHERE id = (SELECT id FROM jobs WHERE status = 'queued' AND run_after <= NOW()
                           ORDER BY priority, run_after, id FOR UPDATE SKIP LOCKED LIMIT 1)
               RETURNING *""",
            (worker_id,),
        ).fetchone()


def heartbeat(job_id: int, worker_id: str, progress: dict | None = None) -> None:
    with pool.connection() as conn:
        conn.execute("UPDATE jobs SET heartbeat_at = NOW(), progress = COALESCE(%s, progress) "
                     "WHERE id = %s AND locked_by = %s", (Jsonb(progress) if progress else None, job_id, worker_id))


def complete(job_id: int, worker_id: str, result: dict | None = None) -> None:
    with pool.connection() as conn:
        conn.execute("UPDATE jobs SET status = 'done', result = %s, finished_at = NOW(), locked_by = '' "
                     "WHERE id = %s AND locked_by = %s", (Jsonb(result or {}), job_id, worker_id))


def fail(job: dict, worker_id: str, code: str, error: str = "") -> None:
    """Ретрай с экспонентой 30 с → 30 мин, или error, если код не ретраится / попытки кончились."""
    retry = code not in NON_RETRYABLE and job["attempts"] < job["max_attempts"]
    delay = min(30 * 2 ** (job["attempts"] - 1), 1800) if retry else 0
    with pool.connection() as conn:
        conn.execute(
            """UPDATE jobs SET status = %s, run_after = NOW() + make_interval(secs => %s),
                      finished_at = CASE WHEN %s THEN NULL ELSE NOW() END, locked_by = '', error_code = %s, error = %s
               WHERE id = %s AND locked_by = %s AND status = 'running'""",
            ("queued" if retry else "error", delay, retry, code[:100], error[:1000], job["id"], worker_id),
        )


def requeue_stale() -> int:
    """Воркер умер посреди задачи (нет heartbeat) — вернуть в очередь."""
    with pool.connection() as conn:
        return conn.execute(
            """UPDATE jobs SET status = CASE WHEN attempts < max_attempts THEN 'queued' ELSE 'error' END,
                      finished_at = CASE WHEN attempts < max_attempts THEN NULL ELSE NOW() END,
                      run_after = NOW(), locked_by = '', error_code = 'stale'
               WHERE status = 'running' AND heartbeat_at < NOW() - make_interval(secs => %s)""",
            (STALE_AFTER,),
        ).rowcount


def claim_schedule(name: str, interval_seconds: int) -> bool:
    """True — пора запускать, и запуск достался нам (переживает рестарты, не дублируется между воркерами)."""
    with pool.connection() as conn:
        return conn.execute(
            """INSERT INTO job_schedules (name, last_run_at) VALUES (%s, NOW())
               ON CONFLICT (name) DO UPDATE SET last_run_at = NOW()
               WHERE job_schedules.last_run_at <= NOW() - make_interval(secs => %s)
               RETURNING name""",
            (name, interval_seconds),
        ).fetchone() is not None


def purge_finished(days: int = 14) -> None:
    with pool.connection() as conn:
        conn.execute("DELETE FROM jobs WHERE status IN ('done', 'error') "
                     "AND finished_at < NOW() - make_interval(days => %s)", (days,))


def queue_stats() -> list[dict]:
    with pool.connection() as conn:
        return conn.execute(
            "SELECT kind, status, COUNT(*)::int AS count, MIN(created_at) AS oldest FROM jobs "
            "WHERE status IN ('queued', 'running', 'error') GROUP BY kind, status ORDER BY kind, status").fetchall()
