"""Участники организации, роли и приглашения.
owner — всё; admin — всё, кроме владельцев; developer — домены, ключи, вебхуки, подавления; viewer — только смотрит
(ключи и вебхуки не видит)."""
import hashlib
import secrets

from app import system_mail
from app.config import settings
from app.db import pool
from app.errors import DomainError

ROLES = ("owner", "admin", "developer", "viewer")
LEVEL = {"viewer": 0, "developer": 1, "admin": 2, "owner": 3}
INVITE_DAYS = 7


def role_of(user_id: int, org_id: int) -> str | None:
    with pool.connection() as conn:
        row = conn.execute("SELECT role FROM org_members WHERE org_id = %s AND user_id = %s",
                           (org_id, user_id)).fetchone()
    return row["role"] if row else None


def require_role(user_id: int, org_id: int, min_role: str) -> str:
    role = role_of(user_id, org_id)
    if role is None:
        raise DomainError("not_found", 404)   # чужая организация — как будто её нет
    if LEVEL.get(role, 0) < LEVEL[min_role]:
        raise DomainError("forbidden", 403)
    return role


def list_members(org_id: int) -> dict:
    with pool.connection() as conn:
        members = conn.execute(
            """SELECT u.id AS user_id, u.email, m.role, m.created_at, u.two_factor_at IS NOT NULL AS two_factor
               FROM org_members m JOIN users u ON u.id = m.user_id WHERE m.org_id = %s ORDER BY m.created_at""",
            (org_id,)).fetchall()
        invites = conn.execute(
            """SELECT id, email, role, expires_at, created_at FROM org_invites
               WHERE org_id = %s AND accepted_at IS NULL AND expires_at > NOW() ORDER BY id""", (org_id,)).fetchall()
    return {"members": members, "invites": invites}


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def invite(org_id: int, email: str, role: str, by_user: int, by_role: str) -> dict:
    if role not in ROLES:
        raise DomainError("invalid", 422)
    if role == "owner" and by_role != "owner":
        raise DomainError("forbidden", 403)
    email = email.strip().lower()
    token = secrets.token_urlsafe(24)
    with pool.connection() as conn, conn.transaction():
        already = conn.execute(
            """SELECT 1 FROM org_members m JOIN users u ON u.id = m.user_id
               WHERE m.org_id = %s AND lower(u.email) = %s""", (org_id, email)).fetchone()
        if already:
            raise DomainError("already_member", 409)
        conn.execute("DELETE FROM org_invites WHERE org_id = %s AND lower(email) = %s AND accepted_at IS NULL",
                     (org_id, email))
        row = conn.execute(
            """INSERT INTO org_invites (org_id, email, role, token_hash, invited_by, expires_at)
               VALUES (%s, %s, %s, %s, %s, NOW() + make_interval(days => %s)) RETURNING id""",
            (org_id, email, role, _token_hash(token), by_user, INVITE_DAYS)).fetchone()
        org = conn.execute("SELECT name FROM organizations WHERE id = %s", (org_id,)).fetchone()
    link = f"{settings.base_url}/invite/{token}"
    sent = system_mail.send(email, f"Приглашение в «{org['name']}» — {settings.app_name}", [
        f"Вас пригласили в организацию «{org['name']}» в {settings.app_name}.",
        f"Принять приглашение: {link}",
        f"Ссылка действует {INVITE_DAYS} дней. Если вы не ждали письма — просто игнорируйте его.",
    ])
    # если почта платформы не настроена — ссылку можно передать вручную
    return {"id": row["id"], "sent": sent, "link": "" if sent else link}


def _find_invite(token: str) -> dict:
    with pool.connection() as conn:
        row = conn.execute(
            """SELECT i.id, i.org_id, i.email, i.role, o.name AS org_name FROM org_invites i
               JOIN organizations o ON o.id = i.org_id
               WHERE i.token_hash = %s AND i.accepted_at IS NULL AND i.expires_at > NOW()""",
            (_token_hash(token),)).fetchone()
    if row is None:
        raise DomainError("invite_invalid", 404)
    return row


def invite_info(token: str) -> dict:
    inv = _find_invite(token)
    with pool.connection() as conn:
        exists = conn.execute("SELECT 1 FROM users WHERE lower(email) = %s", (inv["email"],)).fetchone() is not None
    return {"org_name": inv["org_name"], "email": inv["email"], "role": inv["role"], "has_account": exists}


def accept(token: str, user_id: int) -> int:
    """Принять может только пользователь с той же почтой. Почта при этом считается подтверждённой."""
    inv = _find_invite(token)
    with pool.connection() as conn, conn.transaction():
        user = conn.execute("SELECT email FROM users WHERE id = %s", (user_id,)).fetchone()
        if user is None or user["email"].lower() != inv["email"]:
            raise DomainError("invite_other_email", 403)
        conn.execute("INSERT INTO org_members (org_id, user_id, role) VALUES (%s, %s, %s) ON CONFLICT DO NOTHING",
                     (inv["org_id"], user_id, inv["role"]))
        conn.execute("UPDATE org_invites SET accepted_at = NOW() WHERE id = %s", (inv["id"],))
        conn.execute("UPDATE users SET email_verified_at = COALESCE(email_verified_at, NOW()) WHERE id = %s",
                     (user_id,))
    return inv["org_id"]


def revoke_invite(org_id: int, invite_id: int) -> None:
    with pool.connection() as conn:
        if conn.execute("DELETE FROM org_invites WHERE id = %s AND org_id = %s AND accepted_at IS NULL",
                        (invite_id, org_id)).rowcount == 0:
            raise DomainError("not_found", 404)


def _owners(conn, org_id: int) -> int:
    return conn.execute("SELECT COUNT(*)::int AS n FROM org_members WHERE org_id = %s AND role = 'owner'",
                        (org_id,)).fetchone()["n"]


def set_role(org_id: int, user_id: int, role: str, by_role: str) -> None:
    if role not in ROLES:
        raise DomainError("invalid", 422)
    with pool.connection() as conn, conn.transaction():
        cur = conn.execute("SELECT role FROM org_members WHERE org_id = %s AND user_id = %s FOR UPDATE",
                           (org_id, user_id)).fetchone()
        if cur is None:
            raise DomainError("not_found", 404)
        if by_role != "owner" and "owner" in (cur["role"], role):
            raise DomainError("forbidden", 403)   # владельцев назначает и снимает только владелец
        if cur["role"] == "owner" and role != "owner" and _owners(conn, org_id) <= 1:
            raise DomainError("last_owner", 409)
        conn.execute("UPDATE org_members SET role = %s WHERE org_id = %s AND user_id = %s", (role, org_id, user_id))


def remove(org_id: int, user_id: int, by_user: int, by_role: str) -> None:
    """Админ убирает участника или участник уходит сам. Последнего владельца убрать нельзя."""
    with pool.connection() as conn, conn.transaction():
        cur = conn.execute("SELECT role FROM org_members WHERE org_id = %s AND user_id = %s FOR UPDATE",
                           (org_id, user_id)).fetchone()
        if cur is None:
            raise DomainError("not_found", 404)
        if user_id != by_user and (LEVEL[by_role] < LEVEL["admin"] or (cur["role"] == "owner" and by_role != "owner")):
            raise DomainError("forbidden", 403)
        if cur["role"] == "owner" and _owners(conn, org_id) <= 1:
            raise DomainError("last_owner", 409)
        conn.execute("DELETE FROM org_members WHERE org_id = %s AND user_id = %s", (org_id, user_id))
