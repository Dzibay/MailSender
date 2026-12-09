"""Пользователи и организации клиентов: вход, 2FA кодом на почту, подтверждение почты, сброс пароля."""
import hashlib
import secrets

from psycopg.errors import UniqueViolation

from app import codes, system_mail
from app.db import pool
from app.errors import DomainError
from app.passwords import hash_password, verify_password
from app.web_auth import make_session, make_ticket, verify_ticket

MIN_PASSWORD = 10


def create_user(conn, email: str, password: str, *, verified: bool = False) -> int:
    password = password.strip()   # пробел по краям — почти всегда случайность (копирование, клавиатура телефона)
    if len(password) < MIN_PASSWORD:
        raise DomainError("weak_password", 422)
    try:
        with conn.transaction():
            row = conn.execute(
                """INSERT INTO users (email, password_hash, session_mark, email_verified_at)
                   VALUES (%s, %s, %s, CASE WHEN %s THEN NOW() END) RETURNING id""",
                (email.strip().lower(), hash_password(password), secrets.token_hex(8), verified),
            ).fetchone()
    except UniqueViolation as exc:
        raise DomainError("email_taken", 409) from exc
    return row["id"]


def create_account(email: str, password: str, org_name: str, *, status: str = "review",
                   trust: str | None = None, trust_mode: str = "auto") -> dict:
    """Новая организация + её владелец. status='active' — когда клиента заводит админ (почта считается проверенной).
    trust: start — стартовые пулы, trusted — основные; None — как в настройке new_client_trust.
    trust_mode: auto — дальше уровень меняет рейтинг; manual — закреплён."""
    from app.clients import TRUST_LEVELS, TRUST_MODES, setup_new_client  # noqa: PLC0415
    from app.settings_store import get_setting  # noqa: PLC0415
    if trust is None:
        trust = get_setting("new_client_trust", "start").strip()
        trust = trust if trust in TRUST_LEVELS else "start"
    if trust not in TRUST_LEVELS or trust_mode not in TRUST_MODES:
        raise DomainError("invalid", 422)
    with pool.connection() as conn, conn.transaction():
        uid = create_user(conn, email, password, verified=status == "active")
        org = conn.execute("""INSERT INTO organizations (name, status, trust, trust_mode, trust_at)
                              VALUES (%s, %s, %s, %s, NOW()) RETURNING id""",
                           (org_name.strip(), status, trust, trust_mode)).fetchone()
        conn.execute("INSERT INTO org_members (org_id, user_id, role) VALUES (%s, %s, 'owner')", (org["id"], uid))
        if not (trust == "trusted" and trust_mode == "manual"):   # свои бренды — без стартового лимита
            setup_new_client(conn, org["id"])
    return {"user_id": uid, "org_id": org["id"], "trust": trust}


def login(email: str, password: str) -> dict:
    """{token} — вошёл; {two_factor, ticket} — пароль верный, код ушёл на почту, дальше login_2fa."""
    with pool.connection() as conn:
        row = conn.execute(
            "SELECT id, email, password_hash, session_mark, blocked_at, two_factor_at FROM users "
            "WHERE lower(email) = lower(%s)", (email.strip(),),
        ).fetchone()
    # сначала без пробелов по краям (так пароли теперь сохраняются), потом как есть — для старых паролей
    if row is None or not (verify_password(password.strip(), row["password_hash"])
                           or (password != password.strip() and verify_password(password, row["password_hash"]))):
        raise DomainError("bad_credentials", 401)
    if row["blocked_at"] is not None:
        raise DomainError("blocked", 403)
    if row["two_factor_at"] is None:
        return {"token": make_session(row["id"], row["session_mark"])}
    try:
        code = codes.issue(row["id"], "login")
    except DomainError:
        code = ""   # код ушёл меньше минуты назад — он ещё действует
    if code and not system_mail.send_code(row["email"], code, "login"):
        raise DomainError("mail_off", 503)
    return {"two_factor": True, "ticket": make_ticket(row["id"], row["session_mark"])}


def _hash_recovery(code: str) -> str:
    return hashlib.sha256(code.strip().lower().replace("-", "").encode()).hexdigest()


def login_2fa(ticket: str, code: str) -> str:
    uid = verify_ticket(ticket)
    if uid is None:
        raise DomainError("ticket_expired", 401)
    code = code.strip()
    if len(code.replace("-", "")) == 8:   # код восстановления xxxx-xxxx (код с почты — 6 цифр): одноразовый
        h = _hash_recovery(code)
        with pool.connection() as conn:
            row = conn.execute(
                """UPDATE users SET recovery_codes = array_remove(recovery_codes, %s)
                   WHERE id = %s AND %s = ANY (recovery_codes) RETURNING session_mark""", (h, uid, h)).fetchone()
        if row is None:
            raise DomainError("bad_code", 422)
        return make_session(uid, row["session_mark"])
    codes.check(uid, "login", code)
    return _session(uid)


def _session(uid: int) -> str:
    with pool.connection() as conn:
        row = conn.execute("SELECT session_mark FROM users WHERE id = %s", (uid,)).fetchone()
    return make_session(uid, row["session_mark"])


def _user(uid: int) -> dict:
    with pool.connection() as conn:
        row = conn.execute("SELECT id, email, password_hash, email_verified_at, two_factor_at FROM users WHERE id = %s",
                           (uid,)).fetchone()
    if row is None:
        raise DomainError("unauthorized", 401)
    return row


# ---------- Подтверждение почты ----------

def send_verify_code(uid: int) -> None:
    user = _user(uid)
    if user["email_verified_at"] is not None:
        return
    if not system_mail.send_code(user["email"], codes.issue(uid, "verify"), "verify"):
        raise DomainError("mail_off", 503)


def confirm_email(uid: int, code: str) -> None:
    codes.check(uid, "verify", code)
    with pool.connection() as conn:
        conn.execute("UPDATE users SET email_verified_at = COALESCE(email_verified_at, NOW()) WHERE id = %s", (uid,))


def require_verified(uid: int) -> None:
    if _user(uid)["email_verified_at"] is None:
        raise DomainError("email_not_verified", 403)


# ---------- Пароль ----------

def _set_password(conn, uid: int, password: str) -> str:
    """Новый пароль + новая session_mark: все старые сессии и билеты гаснут. Возвращает новую сессию."""
    password = password.strip()
    if len(password) < MIN_PASSWORD:
        raise DomainError("weak_password", 422)
    mark = secrets.token_hex(8)
    conn.execute("UPDATE users SET password_hash = %s, session_mark = %s WHERE id = %s",
                 (hash_password(password), mark, uid))
    return make_session(uid, mark)


def change_password(uid: int, old: str, new: str) -> str:
    stored = _user(uid)["password_hash"]
    if not (verify_password(old.strip(), stored) or verify_password(old, stored)):
        raise DomainError("password", 401)
    with pool.connection() as conn:
        return _set_password(conn, uid, new)


def request_reset(email: str) -> None:
    """Молча ничего не делает, если почты нет — чтобы не раскрывать, кто зарегистрирован."""
    with pool.connection() as conn:
        row = conn.execute("SELECT id, email FROM users WHERE lower(email) = lower(%s) AND blocked_at IS NULL",
                           (email.strip(),)).fetchone()
    if row is None:
        return
    try:
        code = codes.issue(row["id"], "reset")
    except DomainError:
        return
    system_mail.send_code(row["email"], code, "reset")


def admin_set_owner_password(org_id: int, password: str) -> str:
    """Админ задаёт новый пароль владельцу организации. Возвращает его почту. Старые сессии гаснут."""
    with pool.connection() as conn, conn.transaction():
        row = conn.execute(
            """SELECT u.id, u.email FROM org_members m JOIN users u ON u.id = m.user_id
               WHERE m.org_id = %s AND m.role = 'owner' ORDER BY m.created_at LIMIT 1""", (org_id,)).fetchone()
        if row is None:
            raise DomainError("not_found", 404)
        _set_password(conn, row["id"], password)
    return row["email"]


def reset_password(email: str, code: str, new: str) -> str:
    with pool.connection() as conn:
        row = conn.execute("SELECT id FROM users WHERE lower(email) = lower(%s) AND blocked_at IS NULL",
                           (email.strip(),)).fetchone()
    if row is None:
        raise DomainError("bad_code", 422)
    if len(new) < MIN_PASSWORD:
        raise DomainError("weak_password", 422)
    codes.check(row["id"], "reset", code)
    with pool.connection() as conn:
        # код пришёл на почту — значит, почта настоящая
        conn.execute("UPDATE users SET email_verified_at = COALESCE(email_verified_at, NOW()) WHERE id = %s",
                     (row["id"],))
        return _set_password(conn, row["id"], new)


# ---------- 2FA кодом на почту ----------

def start_2fa(uid: int) -> None:
    require_verified(uid)
    if not system_mail.send_code(_user(uid)["email"], codes.issue(uid, "enable_2fa"), "enable_2fa"):
        raise DomainError("mail_off", 503)


def enable_2fa(uid: int, code: str) -> list[str]:
    """Включает вход по коду и выдаёт 10 кодов восстановления (показываются один раз)."""
    codes.check(uid, "enable_2fa", code)
    plain = [f"{secrets.token_hex(2)}-{secrets.token_hex(2)}" for _ in range(10)]
    with pool.connection() as conn:
        conn.execute("UPDATE users SET two_factor_at = NOW(), recovery_codes = %s WHERE id = %s",
                     ([_hash_recovery(c) for c in plain], uid))
    return plain


def disable_2fa(uid: int, password: str) -> None:
    if not verify_password(password, _user(uid)["password_hash"]):
        raise DomainError("password", 401)
    with pool.connection() as conn:
        conn.execute("UPDATE users SET two_factor_at = NULL, recovery_codes = '{}' WHERE id = %s", (uid,))


# ---------- Профиль и организации ----------

def profile(user_id: int) -> dict:
    with pool.connection() as conn:
        user = conn.execute(
            """SELECT id, email, email_verified_at, two_factor_at, cardinality(recovery_codes) AS recovery_left,
                      created_at FROM users WHERE id = %s""",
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
        "two_factor": user["two_factor_at"] is not None,
        "recovery_left": user["recovery_left"],
        "mail_ready": system_mail.configured(),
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
