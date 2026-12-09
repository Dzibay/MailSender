"""Шаблоны писем: переменные, версии, предпросмотр.

Переменные: {{ name }} и {{ name | значение по умолчанию }}, вложенные — {{ user.first_name }}.
В HTML значения экранируются. {{unsubscribe_url}} не трогаем — его подставляет отправка.
Каждое сохранение с изменённым содержимым — новая версия; текущую можно откатить на любую прошлую.
"""
import html as html_lib
import re

from psycopg.types.json import Jsonb

from app.db import pool
from app.errors import DomainError
from app.preflight import UNSUB_PLACEHOLDER

_VAR = re.compile(r"\{\{\s*([A-Za-z_][\w.]*)\s*(?:\|\s*(.*?)\s*)?\}\}")
_SLUG = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
RESERVED = {UNSUB_PLACEHOLDER.strip("{} ")}


def _lookup(variables: dict, name: str):
    value = variables
    for part in name.split("."):
        if not isinstance(value, dict) or part not in value:
            return None
        value = value[part]
    return value


def render_part(source: str, variables: dict, *, escape: bool, missing: set | None = None) -> str:
    def sub(m: re.Match) -> str:
        name, default = m.group(1), m.group(2)
        if name in RESERVED:
            return m.group(0)
        value = _lookup(variables, name)
        if value is None or value == "":
            if default is None and missing is not None:
                missing.add(name)
            value = default or ""
        value = str(value)
        return html_lib.escape(value) if escape else value
    return _VAR.sub(sub, source or "")


def render(subject: str, html: str, text: str, variables: dict) -> dict:
    missing: set = set()
    out = {
        "subject": render_part(subject, variables, escape=False, missing=missing).replace("\r", " ").replace("\n", " "),
        "html": render_part(html, variables, escape=True, missing=missing),
        "text": render_part(text, variables, escape=False, missing=missing),
    }
    out["missing"] = sorted(missing)
    return out


def variables_of(*parts: str) -> list[str]:
    names = []
    for part in parts:
        for m in _VAR.finditer(part or ""):
            if m.group(1) not in RESERVED and m.group(1) not in names:
                names.append(m.group(1))
    return names


# ---------- Хранение ----------

def list_templates(org_id: int | None = None) -> list[dict]:
    with pool.connection() as conn:
        return conn.execute(
            """SELECT t.id, t.org_id, o.name AS org_name, t.slug, t.name, t.version, t.updated_at,
                      v.subject, (SELECT COUNT(*)::int FROM template_versions x WHERE x.template_id = t.id) AS versions,
                      (SELECT COUNT(*)::int FROM messages m WHERE m.template_id = t.id
                         AND m.created_at > NOW() - INTERVAL '30 days') AS sent_30d
               FROM templates t JOIN organizations o ON o.id = t.org_id
               LEFT JOIN template_versions v ON v.template_id = t.id AND v.version = t.version
               WHERE (%(org)s::bigint IS NULL OR t.org_id = %(org)s)
               ORDER BY t.updated_at DESC LIMIT 500""", {"org": org_id}).fetchall()


def _template(conn, template_id: int, org_id: int | None) -> dict:
    row = conn.execute("SELECT * FROM templates WHERE id = %s AND (%s::bigint IS NULL OR org_id = %s)",
                       (template_id, org_id, org_id)).fetchone()
    if row is None:
        raise DomainError("not_found", 404)
    return row


def get_template(template_id: int, org_id: int | None = None, version: int | None = None) -> dict:
    with pool.connection() as conn:
        t = _template(conn, template_id, org_id)
        v = conn.execute("SELECT version, subject, html, text, sample, note, created_at FROM template_versions "
                         "WHERE template_id = %s AND version = %s", (template_id, version or t["version"])).fetchone()
        if v is None:
            raise DomainError("not_found", 404)
        versions = conn.execute("SELECT version, note, subject, created_at FROM template_versions WHERE template_id = %s "
                                "ORDER BY version DESC LIMIT 100", (template_id,)).fetchall()
    return {**t, "content": v, "versions": versions,
            "variables": variables_of(v["subject"], v["html"], v["text"])}


def save_template(org_id: int, template_id: int | None, data: dict) -> dict:
    """Создать шаблон или сохранить новую версию (если содержимое изменилось)."""
    slug = str(data.get("slug") or "").strip().lower()
    name = str(data.get("name") or "").strip()[:120]
    if not _SLUG.match(slug) or not name:
        raise DomainError("bad_slug", 422)
    subject, html, text = (str(data.get(k) or "") for k in ("subject", "html", "text"))
    if not subject.strip() or not (html.strip() or text.strip()):
        raise DomainError("empty_body", 422)
    sample = data.get("sample") if isinstance(data.get("sample"), dict) else {}
    note = str(data.get("note") or "")[:300]
    with pool.connection() as conn, conn.transaction():
        if conn.execute("SELECT 1 FROM templates WHERE org_id = %s AND lower(slug) = %s AND id <> %s",
                        (org_id, slug, template_id or 0)).fetchone():
            raise DomainError("slug_taken", 409)
        if template_id is None:
            t = conn.execute("INSERT INTO templates (org_id, slug, name) VALUES (%s, %s, %s) RETURNING *",
                             (org_id, slug, name)).fetchone()
        else:
            t = _template(conn, template_id, org_id)
            conn.execute("SELECT 1 FROM templates WHERE id = %s FOR UPDATE", (t["id"],))
        cur = conn.execute("SELECT subject, html, text, sample FROM template_versions WHERE template_id = %s AND version = %s",
                           (t["id"], t["version"])).fetchone()
        version = t["version"]
        if cur is None or (cur["subject"], cur["html"], cur["text"], cur["sample"]) != (subject, html, text, sample):
            version = (conn.execute("SELECT COALESCE(MAX(version), 0) AS v FROM template_versions WHERE template_id = %s",
                                    (t["id"],)).fetchone()["v"]) + 1
            conn.execute("""INSERT INTO template_versions (template_id, version, subject, html, text, sample, note)
                            VALUES (%s, %s, %s, %s, %s, %s, %s)""",
                         (t["id"], version, subject, html, text, Jsonb(sample), note))
        conn.execute("UPDATE templates SET slug = %s, name = %s, version = %s, updated_at = NOW() WHERE id = %s",
                     (slug, name, version, t["id"]))
    return {"id": t["id"], "version": version}


def set_version(template_id: int, org_id: int | None, version: int) -> dict:
    with pool.connection() as conn, conn.transaction():
        t = _template(conn, template_id, org_id)
        if conn.execute("SELECT 1 FROM template_versions WHERE template_id = %s AND version = %s",
                        (t["id"], version)).fetchone() is None:
            raise DomainError("not_found", 404)
        conn.execute("UPDATE templates SET version = %s, updated_at = NOW() WHERE id = %s", (version, t["id"]))
    return {"id": t["id"], "version": version}


def delete_template(template_id: int, org_id: int | None) -> None:
    with pool.connection() as conn:
        _template(conn, template_id, org_id)
        conn.execute("DELETE FROM templates WHERE id = %s", (template_id,))


def resolve(conn, org_id: int, ref, version: int | None = None) -> dict:
    """Шаблон для отправки: по slug или номеру; версия — текущая или указанная."""
    ref = str(ref).strip()
    t = conn.execute(
        "SELECT id, version FROM templates WHERE org_id = %s AND (lower(slug) = lower(%s) OR id::text = %s)",
        (org_id, ref, ref)).fetchone()
    if t is None:
        raise DomainError("template_not_found", 404)
    v = conn.execute("SELECT version, subject, html, text FROM template_versions WHERE template_id = %s AND version = %s",
                     (t["id"], version or t["version"])).fetchone()
    if v is None:
        raise DomainError("template_not_found", 404)
    return {"template_id": t["id"], **v}
