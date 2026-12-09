"""Пользователи и организации клиентов. 2FA (TOTP) и подтверждение почты — этап 3 (см. docs/plan.md)."""
import secrets

from psycopg.errors import UniqueViolation

from app.db import pool
from app.errors import DomainError
from app.passwords import hash_password, verify_password
from app.web_auth import make_session

MIN_PASSWORD = 10


def create_account(email: str, password: str, org_name: str, *, status: str = "review") -> dict:
    """Новая организация + её владелец. status='active' — когда клиента заводит админ."""
    if len(password) < MIN_PASSWORD:
        raise DomainError("weak_password", 422)
    email = email.strip().lower()
    try:
        with pool.connection() as conn:
            user = conn.execute(
                "INSERT INTO users (email, password_hash, session_mark) VALUES (%s, %s, %s) RETURNING id",
                (email, hash_password(password), secrets.token_hex(8)),
            ).fetchone()
            org = conn.execute(
                "INSERT INTO organizations (name, status) VALUES (%s, %s) RETURNING id",
                (org_name.strip(), status),
            ).fetchone()
            conn.execute("INSERT INTO org_members (org_id, user_id, role) VALUES (%s, %s, 'owner')",
                         (org["id"], user["id"]))
    except UniqueViolation as exc:
        raise DomainError("email_taken", 409) from exc
    return {"user_id": user["id"], "org_id": org["id"]}


def login(email: str, password: str) -> str:
    with pool.connection() as conn:
        row = conn.execute(
            "SELECT id, password_hash, session_mark, blocked_at FROM users WHERE lower(email) = lower(%s)",
            (email.strip(),),
        ).fetchone()
    if row is None or not verify_password(password, row["password_hash"]):
        raise DomainError("bad_credentials", 401)
    if row["blocked_at"] is not None:
        raise DomainError("blocked", 403)
    return make_session(row["id"], row["session_mark"])


def profile(user_id: int) -> dict:
    with pool.connection() as conn:
        user = conn.execute(
            "SELECT id, email, email_verified_at, totp_enabled_at, created_at FROM users WHERE id = %s",
            (user_id,),
        ).fetchone()
        orgs = conn.execute(
            """SELECT o.id, o.name, o.status, o.daily_limit, m.role
               FROM org_members m JOIN organizations o ON o.id = m.org_id
               WHERE m.user_id = %s ORDER BY o.id""",
            (user_id,),
        ).fetchall()
    if user is None:
        raise DomainError("unauthorized", 401)
    return {
        "id": user["id"],
        "email": user["email"],
        "email_verified": user["email_verified_at"] is not None,
        "two_factor": user["totp_enabled_at"] is not None,
        "organizations": orgs,
    }


def list_organizations(limit: int = 200) -> list[dict]:
    with pool.connection() as conn:
        return conn.execute(
            """SELECT o.id, o.name, o.status, o.daily_limit, o.created_at,
                      (SELECT u.email FROM org_members m JOIN users u ON u.id = m.user_id
                       WHERE m.org_id = o.id AND m.role = 'owner' ORDER BY m.created_at LIMIT 1) AS owner_email
               FROM organizations o ORDER BY o.id DESC LIMIT %s""",
            (limit,),
        ).fetchall()


def set_org_status(org_id: int, status: str, reason: str = "") -> None:
    if status not in {"review", "active", "paused", "blocked"}:
        raise DomainError("invalid", 422)
    with pool.connection() as conn:
        cur = conn.execute("UPDATE organizations SET status = %s, paused_reason = %s WHERE id = %s",
                           (status, reason, org_id))
    if cur.rowcount == 0:
        raise DomainError("not_found", 404)
