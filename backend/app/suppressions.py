"""Подавленные адреса клиента. scope all — не шлём ничего, bulk — только массовые письма.

Автоматически: жёсткий отказ (нет ящика / домена) → all, жалоба → bulk, отписка → bulk.
"""
import csv
import io

from app.db import pool
from app.errors import DomainError

SCOPES = ("all", "bulk")
REASONS = ("hard_bounce", "complaint", "unsubscribe", "manual", "import")


def _norm(email: str) -> str:
    email = email.strip().strip("<>").lower()
    if "@" not in email or len(email) > 320 or " " in email:
        raise DomainError("bad_email", 422)
    return email


def suppressed_set(conn, org_id: int, emails: list[str], stream: str) -> set[str]:
    """Какие из адресов нельзя слать этим потоком (в нижнем регистре)."""
    if not emails:
        return set()
    scopes = ["all", "bulk"] if stream == "bulk" else ["all"]
    rows = conn.execute(
        "SELECT lower(email) AS email FROM suppressions WHERE org_id = %s AND lower(email) = ANY (%s) "
        "AND scope = ANY (%s)",
        (org_id, [e.strip().lower() for e in emails], scopes),
    ).fetchall()
    return {r["email"] for r in rows}


def add(conn, org_id: int, email: str, scope: str, reason: str, details: str = "",
        message_id: int | None = None) -> bool:
    """True — адрес подавлен впервые (для этого scope)."""
    return conn.execute(
        """INSERT INTO suppressions (org_id, email, scope, reason, details, message_id)
           VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING RETURNING id""",
        (org_id, email.strip().lower(), scope, reason, details[:500], message_id),
    ).fetchone() is not None


def add_manual(org_id: int, email: str, scope: str = "all", reason: str = "manual") -> dict:
    if scope not in SCOPES:
        raise DomainError("invalid", 422)
    email = _norm(email)
    with pool.connection() as conn:
        if conn.execute("SELECT 1 FROM organizations WHERE id = %s", (org_id,)).fetchone() is None:
            raise DomainError("not_found", 404)
        created = add(conn, org_id, email, scope, reason)
    return {"email": email, "created": created}


def import_csv(org_id: int, content: str, scope: str = "all") -> dict:
    """CSV или просто список адресов: берём первую колонку, где есть @."""
    if scope not in SCOPES:
        raise DomainError("invalid", 422)
    added = skipped = 0
    with pool.connection() as conn, conn.transaction():
        if conn.execute("SELECT 1 FROM organizations WHERE id = %s", (org_id,)).fetchone() is None:
            raise DomainError("not_found", 404)
        for row in csv.reader(io.StringIO(content)):
            cell = next((c for c in row if "@" in c), "")
            try:
                email = _norm(cell)
            except DomainError:
                skipped += 1
                continue
            if add(conn, org_id, email, scope, "import"):
                added += 1
            else:
                skipped += 1
            if added + skipped > 200_000:
                break
    return {"added": added, "skipped": skipped}


def remove(org_id: int | None, suppression_id: int) -> None:
    with pool.connection() as conn:
        cur = conn.execute("DELETE FROM suppressions WHERE id = %s AND (%s::bigint IS NULL OR org_id = %s)",
                           (suppression_id, org_id, org_id))
    if cur.rowcount == 0:
        raise DomainError("not_found", 404)


def list_suppressions(org_id: int | None = None, q: str = "", reason: str = "", limit: int = 100,
                      before_id: int | None = None) -> list[dict]:
    with pool.connection() as conn:
        return conn.execute(
            """SELECT s.id, s.org_id, o.name AS org_name, s.email, s.scope, s.reason, s.details, s.created_at
               FROM suppressions s JOIN organizations o ON o.id = s.org_id
               WHERE (%(org)s::bigint IS NULL OR s.org_id = %(org)s)
                 AND (%(reason)s = '' OR s.reason = %(reason)s)
                 AND (%(before)s::bigint IS NULL OR s.id < %(before)s)
                 AND (%(q)s = '' OR lower(s.email) LIKE '%%' || lower(%(q)s) || '%%')
               ORDER BY s.id DESC LIMIT %(limit)s""",
            {"org": org_id, "reason": reason, "before": before_id, "q": q.strip(), "limit": min(limit, 500)},
        ).fetchall()


def export_csv(org_id: int) -> str:
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(["email", "scope", "reason", "created_at"])
    with pool.connection() as conn:
        for r in conn.execute("SELECT email, scope, reason, created_at FROM suppressions WHERE org_id = %s ORDER BY id",
                              (org_id,)):
            w.writerow([r["email"], r["scope"], r["reason"], r["created_at"].isoformat()])
    return out.getvalue()
