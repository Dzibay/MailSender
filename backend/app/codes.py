"""Одноразовые 6-значные коды на почту. 15 минут, 5 попыток, не чаще раза в минуту на цель."""
import hashlib
import hmac
import secrets

from app.db import pool
from app.errors import DomainError
from app.web_auth import _secret

TTL_MIN = 15
MAX_ATTEMPTS = 5
RESEND_SEC = 60


def _hash(user_id: int | None, purpose: str, code: str) -> str:
    return hmac.new(_secret(), f"{user_id}:{purpose}:{code}".encode(), hashlib.sha256).hexdigest()


def issue(user_id: int | None, purpose: str) -> str:
    """Новый код; старые неиспользованные коды этой цели гаснут. too_soon — если прошлый отправлен < минуты назад."""
    code = f"{secrets.randbelow(1_000_000):06d}"
    with pool.connection() as conn, conn.transaction():
        last = conn.execute(
            """SELECT created_at > NOW() - make_interval(secs => %s) AS fresh FROM auth_codes
               WHERE user_id IS NOT DISTINCT FROM %s AND purpose = %s ORDER BY id DESC LIMIT 1""",
            (RESEND_SEC, user_id, purpose)).fetchone()
        if last and last["fresh"]:
            raise DomainError("too_soon", 429)
        conn.execute("UPDATE auth_codes SET used_at = NOW() WHERE user_id IS NOT DISTINCT FROM %s AND purpose = %s "
                     "AND used_at IS NULL", (user_id, purpose))
        conn.execute(
            """INSERT INTO auth_codes (user_id, purpose, code_hash, expires_at)
               VALUES (%s, %s, %s, NOW() + make_interval(mins => %s))""",
            (user_id, purpose, _hash(user_id, purpose, code), TTL_MIN))
    return code


def check(user_id: int | None, purpose: str, code: str) -> None:
    """Гасит код при успехе. bad_code — неверный, истёк или попытки кончились."""
    code = "".join(ch for ch in code if ch.isdigit())
    ok = False
    with pool.connection() as conn, conn.transaction():
        row = conn.execute(
            """SELECT id, code_hash, attempts FROM auth_codes
               WHERE user_id IS NOT DISTINCT FROM %s AND purpose = %s AND used_at IS NULL AND expires_at > NOW()
               ORDER BY id DESC LIMIT 1 FOR UPDATE""", (user_id, purpose)).fetchone()
        if row is not None and row["attempts"] < MAX_ATTEMPTS:
            ok = hmac.compare_digest(row["code_hash"], _hash(user_id, purpose, code))
            # неудачная попытка должна сохраниться — поэтому ошибка бросается уже после транзакции
            conn.execute(f"UPDATE auth_codes SET {'used_at = NOW()' if ok else 'attempts = attempts + 1'} "
                         "WHERE id = %s", (row["id"],))
    if not ok:
        raise DomainError("bad_code", 422)


def purge_old() -> None:
    with pool.connection() as conn:
        conn.execute("DELETE FROM auth_codes WHERE created_at < NOW() - INTERVAL '7 days'")
        conn.execute("DELETE FROM org_invites WHERE accepted_at IS NULL AND expires_at < NOW() - INTERVAL '30 days'")
