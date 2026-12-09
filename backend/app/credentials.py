"""Доступы клиентов к отправке: SMTP-учётки и ключи API.

Пароли и ключи генерируем сами (высокая энтропия), храним только sha256, показываем один раз.
У каждого доступа есть поток (transactional / bulk) — по нему письмо попадает в свой пул IP.
"""
import hashlib
import hmac
import secrets

from app.db import pool
from app.domains import normalize_domain
from app.errors import DomainError

STREAMS = ("transactional", "bulk")
SCOPES = ("send", "read", "manage")
KEY_PREFIX = "pch_"


def _hash(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


def _check_stream(stream: str) -> None:
    if stream not in STREAMS:
        raise DomainError("bad_stream", 422)


def _domains(raw: list[str]) -> list[str]:
    return sorted({normalize_domain(d) for d in raw if d.strip()})


def _org_exists(conn, org_id: int) -> None:
    if conn.execute("SELECT 1 FROM organizations WHERE id = %s", (org_id,)).fetchone() is None:
        raise DomainError("not_found", 404)


# ---------- SMTP ----------

def create_smtp(org_id: int, name: str, stream: str, allowed_domains: list[str]) -> dict:
    _check_stream(stream)
    domains = _domains(allowed_domains)
    username = f"o{org_id}-{'tx' if stream == 'transactional' else 'bulk'}-{secrets.token_hex(3)}"
    password = secrets.token_urlsafe(24)
    with pool.connection() as conn:
        _org_exists(conn, org_id)
        row = conn.execute(
            """INSERT INTO smtp_credentials (org_id, name, username, secret_hash, stream, allowed_domains)
               VALUES (%s, %s, %s, %s, %s, %s) RETURNING id""",
            (org_id, name.strip(), username, _hash(password), stream, domains),
        ).fetchone()
    # пароль — только в этом ответе
    return {"id": row["id"], "username": username, "password": password, "stream": stream}


def list_smtp(org_id: int | None = None) -> list[dict]:
    with pool.connection() as conn:
        return conn.execute(
            """SELECT c.id, c.org_id, o.name AS org_name, c.name, c.username, c.stream, c.allowed_domains,
                      c.last_used_at, c.last_ip, c.disabled_at, c.created_at
               FROM smtp_credentials c JOIN organizations o ON o.id = c.org_id
               WHERE %s::bigint IS NULL OR c.org_id = %s ORDER BY c.org_id, c.id""",
            (org_id, org_id),
        ).fetchall()


def set_smtp_disabled(cred_id: int, disabled: bool, org_id: int | None = None) -> None:
    with pool.connection() as conn:
        cur = conn.execute("UPDATE smtp_credentials SET disabled_at = CASE WHEN %s THEN NOW() END "
                           "WHERE id = %s AND (%s::bigint IS NULL OR org_id = %s)", (disabled, cred_id, org_id, org_id))
    if cur.rowcount == 0:
        raise DomainError("not_found", 404)


def verify_smtp(username: str, password: str, ip: str = "") -> dict | None:
    """Проверка логина из KumoMTA. None — отказ (без объяснения причин наружу)."""
    with pool.connection() as conn:
        row = conn.execute(
            """SELECT c.id, c.org_id, c.secret_hash, c.stream, c.allowed_domains, c.disabled_at, o.status AS org_status
               FROM smtp_credentials c JOIN organizations o ON o.id = c.org_id
               WHERE lower(c.username) = lower(%s)""",
            (username.strip(),),
        ).fetchone()
        if row is None or not hmac.compare_digest(row["secret_hash"], _hash(password)):
            return None
        if row["disabled_at"] is not None or row["org_status"] not in ("active", "review"):
            return None
        conn.execute("UPDATE smtp_credentials SET last_used_at = NOW(), last_ip = %s WHERE id = %s",
                     (ip[:64], row["id"]))
    return {"credential_id": row["id"], "org_id": row["org_id"], "stream": row["stream"],
            "allowed_domains": row["allowed_domains"]}


# ---------- API-ключи ----------

def create_api_key(org_id: int, name: str, stream: str, scopes: list[str], allowed_domains: list[str]) -> dict:
    _check_stream(stream)
    scopes = sorted(set(scopes or ["send", "read"]))
    if any(s not in SCOPES for s in scopes):
        raise DomainError("invalid", 422)
    prefix = secrets.token_hex(5)
    key = f"{KEY_PREFIX}{prefix}_{secrets.token_urlsafe(30)}"
    with pool.connection() as conn:
        _org_exists(conn, org_id)
        row = conn.execute(
            """INSERT INTO api_keys (org_id, name, prefix, secret_hash, stream, scopes, allowed_domains)
               VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id""",
            (org_id, name.strip(), prefix, _hash(key), stream, scopes, _domains(allowed_domains)),
        ).fetchone()
    return {"id": row["id"], "key": key, "prefix": prefix, "stream": stream}


def list_api_keys(org_id: int | None = None) -> list[dict]:
    with pool.connection() as conn:
        return conn.execute(
            """SELECT k.id, k.org_id, o.name AS org_name, k.name, k.prefix, k.stream, k.scopes, k.allowed_domains,
                      k.last_used_at, k.last_ip, k.revoked_at, k.created_at
               FROM api_keys k JOIN organizations o ON o.id = k.org_id
               WHERE %s::bigint IS NULL OR k.org_id = %s ORDER BY k.org_id, k.id""",
            (org_id, org_id),
        ).fetchall()


def revoke_api_key(key_id: int, org_id: int | None = None) -> None:
    with pool.connection() as conn:
        cur = conn.execute("UPDATE api_keys SET revoked_at = NOW() WHERE id = %s AND revoked_at IS NULL "
                           "AND (%s::bigint IS NULL OR org_id = %s)", (key_id, org_id, org_id))
    if cur.rowcount == 0:
        raise DomainError("not_found", 404)


def verify_api_key(key: str, ip: str = "", scope: str = "send") -> dict:
    """Ключ из заголовка Authorization: Bearer pch_<prefix>_<secret>."""
    if not key.startswith(KEY_PREFIX) or key.count("_") < 2:
        raise DomainError("unauthorized", 401)
    prefix = key[len(KEY_PREFIX):].split("_", 1)[0]
    with pool.connection() as conn:
        row = conn.execute(
            """SELECT k.id, k.org_id, k.secret_hash, k.stream, k.scopes, k.allowed_domains, k.revoked_at,
                      o.status AS org_status
               FROM api_keys k JOIN organizations o ON o.id = k.org_id WHERE k.prefix = %s""",
            (prefix,),
        ).fetchone()
        if row is None or row["revoked_at"] is not None or not hmac.compare_digest(row["secret_hash"], _hash(key)):
            raise DomainError("unauthorized", 401)
        if scope not in row["scopes"]:
            raise DomainError("forbidden", 403)
        if row["org_status"] not in ("active", "review"):
            raise DomainError("org_paused", 403)
        conn.execute("UPDATE api_keys SET last_used_at = NOW(), last_ip = %s WHERE id = %s", (ip[:64], row["id"]))
    return {"api_key_id": row["id"], "org_id": row["org_id"], "stream": row["stream"],
            "allowed_domains": row["allowed_domains"]}
