"""Домены отправки клиентов: DKIM-ключи, нужные DNS-записи, проверка DNS.

Схема для домена brand.ru (письма от no-reply@brand.ru):
  - DKIM:        TXT  <selector>._domainkey.brand.ru  = v=DKIM1; k=rsa; p=<ключ>   (обязательно)
  - Return-path: CNAME bounce.brand.ru → bounce.pochtar.org                       (обязательно)
                 там наши MX и SPF — envelope-from bounce@bounce.brand.ru выравнивается с brand.ru
  - DMARC:       TXT  _dmarc.brand.ru = v=DMARC1; p=none; …                       (рекомендуем)
SPF основного домена не трогаем: выравнивание SPF идёт через bounce-поддомен.
"""
import base64
import re
from datetime import date

import dns.exception
import dns.resolver
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from psycopg.errors import UniqueViolation
from psycopg.types.json import Jsonb

from app.alerts import raise_alert, resolve_alert
from app.config import settings
from app.db import pool
from app.errors import DomainError
from app.token_crypto import decrypt_secret, encrypt_secret

_DOMAIN_RE = re.compile(r"^(?=.{4,253}$)([a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")


def normalize_domain(raw: str) -> str:
    domain = raw.strip().lower().rstrip(".")
    if domain.startswith("http://") or domain.startswith("https://") or "@" in domain:
        domain = domain.split("@")[-1].split("//")[-1].split("/")[0]
    try:
        domain = domain.encode("idna").decode()
    except UnicodeError as exc:
        raise DomainError("bad_domain", 422) from exc
    if not _DOMAIN_RE.match(domain):
        raise DomainError("bad_domain", 422)
    return domain


def _new_dkim_key() -> tuple[str, str]:
    """RSA 2048: (PEM закрытого ключа, base64 открытого для TXT p=)."""
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                            serialization.NoEncryption()).decode()
    pub = key.public_key().public_bytes(serialization.Encoding.DER,
                                        serialization.PublicFormat.SubjectPublicKeyInfo)
    return pem, base64.b64encode(pub).decode()


def _selector() -> str:
    return f"{settings.dkim_selector_prefix}{date.today():%Y%m}"


def create_domain(org_id: int, raw_domain: str) -> dict:
    domain = normalize_domain(raw_domain)
    pem, pub = _new_dkim_key()
    try:
        with pool.connection() as conn:
            if conn.execute("SELECT 1 FROM organizations WHERE id = %s", (org_id,)).fetchone() is None:
                raise DomainError("not_found", 404)
            row = conn.execute(
                "INSERT INTO sending_domains (org_id, domain, bounce_host) VALUES (%s, %s, %s) RETURNING id",
                (org_id, domain, f"bounce.{domain}"),
            ).fetchone()
            conn.execute(
                "INSERT INTO dkim_keys (domain_id, selector, private_key_enc, public_key) VALUES (%s, %s, %s, %s)",
                (row["id"], _selector(), encrypt_secret(pem), pub),
            )
    except UniqueViolation as exc:
        raise DomainError("domain_taken", 409) from exc
    return get_domain(row["id"])


def _dns_records(domain: dict, key: dict | None) -> list[dict]:
    """Записи, которые клиент добавляет у своего регистратора."""
    records = []
    if key:
        records.append({"kind": "dkim", "type": "TXT", "required": True,
                        "host": f"{key['selector']}._domainkey.{domain['domain']}",
                        "value": f"v=DKIM1; k=rsa; p={key['public_key']}"})
    records.append({"kind": "return_path", "type": "CNAME", "required": True,
                    "host": domain["bounce_host"], "value": settings.bounce_host})
    records.append({"kind": "dmarc", "type": "TXT", "required": False,
                    "host": f"_dmarc.{domain['domain']}",
                    "value": "v=DMARC1; p=none; adkim=r; aspf=r",
                    "hint": "Если DMARC уже есть — не меняйте его."})
    return records


def get_domain(domain_id: int, org_id: int | None = None) -> dict:
    with pool.connection() as conn:
        domain = conn.execute(
            """SELECT d.*, o.name AS org_name FROM sending_domains d JOIN organizations o ON o.id = d.org_id
               WHERE d.id = %s AND (%s::bigint IS NULL OR d.org_id = %s)""",
            (domain_id, org_id, org_id),
        ).fetchone()
        if domain is None:
            raise DomainError("not_found", 404)
        key = conn.execute("SELECT selector, public_key FROM dkim_keys WHERE domain_id = %s AND status = 'active'",
                           (domain_id,)).fetchone()
    return {**domain, "selector": key["selector"] if key else "", "records": _dns_records(domain, key)}


def list_domains(org_id: int | None = None) -> list[dict]:
    with pool.connection() as conn:
        return conn.execute(
            """SELECT d.id, d.org_id, o.name AS org_name, d.domain, d.status, d.checks, d.checked_at,
                      d.verified_at, d.manual_verified, d.created_at
               FROM sending_domains d JOIN organizations o ON o.id = d.org_id
               WHERE %s::bigint IS NULL OR d.org_id = %s ORDER BY d.org_id, d.domain""",
            (org_id, org_id),
        ).fetchall()


def delete_domain(domain_id: int, org_id: int | None = None) -> None:
    with pool.connection() as conn:
        if conn.execute("DELETE FROM sending_domains WHERE id = %s AND (%s::bigint IS NULL OR org_id = %s)",
                        (domain_id, org_id, org_id)).rowcount == 0:
            raise DomainError("not_found", 404)


# ---------- Проверка DNS ----------

def _resolver() -> dns.resolver.Resolver:
    r = dns.resolver.Resolver()
    r.lifetime = 6
    return r


def _txt(name: str) -> list[str]:
    try:
        answer = _resolver().resolve(name, "TXT")
    except (dns.resolver.NXDOMAIN, dns.resolver.NoAnswer, dns.resolver.NoNameservers, dns.exception.Timeout):
        return []
    return [b"".join(r.strings).decode(errors="replace") for r in answer]


def _cname(name: str) -> str:
    try:
        answer = _resolver().resolve(name, "CNAME")
    except (dns.resolver.NXDOMAIN, dns.resolver.NoAnswer, dns.resolver.NoNameservers, dns.exception.Timeout):
        return ""
    return str(answer[0].target).rstrip(".").lower()


def _dkim_p(txt: str) -> str:
    tags = dict(part.strip().split("=", 1) for part in txt.split(";") if "=" in part)
    return re.sub(r"\s+", "", tags.get("p", ""))


def check_dns(domain_id: int) -> dict:
    """Проверяет записи и обновляет статус. verified = DKIM + return-path на месте."""
    d = get_domain(domain_id)
    with pool.connection() as conn:
        key = conn.execute("SELECT selector, public_key FROM dkim_keys WHERE domain_id = %s AND status = 'active'",
                           (domain_id,)).fetchone()
    checks: dict = {}

    if key:
        found = _txt(f"{key['selector']}._domainkey.{d['domain']}")
        ok = any(_dkim_p(t) == key["public_key"] for t in found)
        checks["dkim"] = {"ok": ok, "found": found[:3]}
    else:
        checks["dkim"] = {"ok": False, "found": []}

    target = _cname(d["bounce_host"])
    checks["return_path"] = {"ok": target == settings.bounce_host.lower(), "found": [target] if target else []}

    dmarc = [t for t in _txt(f"_dmarc.{d['domain']}") if t.lower().startswith("v=dmarc1")]
    checks["dmarc"] = {"ok": bool(dmarc), "found": dmarc[:1]}

    spf = [t for t in _txt(d["domain"]) if t.lower().startswith("v=spf1")]
    checks["spf"] = {"ok": len(spf) <= 1, "found": spf[:2],
                     "hint": "Несколько SPF-записей ломают проверку — оставьте одну." if len(spf) > 1 else ""}

    dns_ok = checks["dkim"]["ok"] and checks["return_path"]["ok"]
    status = "verified" if dns_ok or d["manual_verified"] else "failed"
    with pool.connection() as conn:
        conn.execute(
            """UPDATE sending_domains SET checks = %s, checked_at = NOW(), status = %s,
                      verified_at = CASE WHEN %s = 'verified' THEN COALESCE(verified_at, NOW()) ELSE NULL END
               WHERE id = %s""",
            (Jsonb(checks), status, status, domain_id),
        )
    if d["status"] == "verified" and status != "verified":
        raise_alert("domain_dns_broken", f"У домена {d['domain']} ({d['org_name']}) пропали DNS-записи — "
                    "отправка с него остановлена", level="critical", dedupe_key=f"domain_dns:{domain_id}")
    elif status == "verified":
        resolve_alert(f"domain_dns:{domain_id}")
    return get_domain(domain_id)


def set_manual_verified(domain_id: int, value: bool) -> dict:
    """Админ подтверждает домен без DNS (например, локальный стенд). Пишется в журнал действий."""
    with pool.connection() as conn:
        cur = conn.execute(
            """UPDATE sending_domains SET manual_verified = %s,
                      status = CASE WHEN %s THEN 'verified' ELSE 'pending' END,
                      verified_at = CASE WHEN %s THEN COALESCE(verified_at, NOW()) ELSE NULL END
               WHERE id = %s""",
            (value, value, value, domain_id),
        )
    if cur.rowcount == 0:
        raise DomainError("not_found", 404)
    return get_domain(domain_id)


# ---------- Для MTA и отправки ----------

def signing_info(domain: str) -> dict | None:
    """DKIM-ключ и bounce-хост проверенного домена — отдаётся только узлам KumoMTA."""
    with pool.connection() as conn:
        row = conn.execute(
            """SELECT d.id, d.org_id, d.domain, d.bounce_host, k.selector, k.private_key_enc
               FROM sending_domains d JOIN dkim_keys k ON k.domain_id = d.id AND k.status = 'active'
               WHERE lower(d.domain) = lower(%s) AND d.status = 'verified'""",
            (domain,),
        ).fetchone()
    if row is None:
        return None
    return {"domain": row["domain"], "org_id": row["org_id"], "bounce_host": row["bounce_host"],
            "selector": row["selector"], "key_pem": decrypt_secret(row["private_key_enc"])}


def verified_domains(org_id: int) -> list[str]:
    with pool.connection() as conn:
        rows = conn.execute("SELECT domain FROM sending_domains WHERE org_id = %s AND status = 'verified'",
                            (org_id,)).fetchall()
    return [r["domain"] for r in rows]


def check_all_due() -> None:
    """Расписание воркера: непроверенные — каждые 15 мин (через очередь), проверенные — раз в сутки."""
    from app.jobs import enqueue
    with pool.connection() as conn:
        rows = conn.execute(
            """SELECT id FROM sending_domains
               WHERE checked_at IS NULL
                  OR (status <> 'verified' AND checked_at < NOW() - INTERVAL '15 minutes'
                      AND created_at > NOW() - INTERVAL '7 days')
                  OR checked_at < NOW() - INTERVAL '1 day'""").fetchall()
    for r in rows:
        enqueue("check_domain_dns", {"domain_id": r["id"]}, dedupe_key=f"dns:{r['id']}")
