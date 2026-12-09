"""Тарифы, баланс клиента и оплата через ЮKassa.

Клиент без тарифа (свои бренды) не платит. С тарифом — каждое принятое письмо списывает
price_per_1000 / 1000 рублей; в журнале денег одна строка списания на клиента в сутки.
Деньги — NUMERIC + Decimal, запись — в транзакции с FOR UPDATE.
"""
import base64
import json
import logging
import urllib.error
import urllib.request
import uuid
from datetime import date
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from app.config import settings
from app.db import pool
from app.errors import DomainError
from app.settings_store import get_setting
from app.token_crypto import decrypt_secret

log = logging.getLogger("app.billing")
_API = "https://api.yookassa.ru/v3"


def money(value) -> Decimal:
    try:
        return Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    except (InvalidOperation, ValueError) as exc:
        raise DomainError("invalid", 422) from exc


# ---------- Тарифы ----------

def list_tariffs(only_active: bool = False) -> list[dict]:
    with pool.connection() as conn:
        return conn.execute(
            f"""SELECT t.*, (SELECT COUNT(*)::int FROM organizations o WHERE o.tariff_id = t.id) AS clients
                FROM tariffs t {'WHERE t.active' if only_active else ''} ORDER BY t.active DESC, t.price_per_1000, t.id"""
        ).fetchall()


def save_tariff(tariff_id: int | None, data: dict) -> dict:
    price = money(data.get("price_per_1000", 0))
    if price < 0 or not str(data.get("name") or "").strip():
        raise DomainError("invalid", 422)
    params = (data["name"].strip()[:100], price, max(int(data.get("daily_limit") or 0), 0),
              str(data.get("description") or "")[:500], bool(data.get("active", True)))
    with pool.connection() as conn:
        if tariff_id:
            row = conn.execute(
                """UPDATE tariffs SET name = %s, price_per_1000 = %s, daily_limit = %s, description = %s, active = %s
                   WHERE id = %s RETURNING *""", (*params, tariff_id)).fetchone()
            if row is None:
                raise DomainError("not_found", 404)
            return row
        return conn.execute(
            """INSERT INTO tariffs (name, price_per_1000, daily_limit, description, active)
               VALUES (%s, %s, %s, %s, %s) RETURNING *""", params).fetchone()


def delete_tariff(tariff_id: int) -> None:
    with pool.connection() as conn:
        if conn.execute("SELECT 1 FROM organizations WHERE tariff_id = %s LIMIT 1", (tariff_id,)).fetchone():
            raise DomainError("tariff_in_use", 409)
        if conn.execute("DELETE FROM tariffs WHERE id = %s", (tariff_id,)).rowcount == 0:
            raise DomainError("not_found", 404)


def default_tariff_id() -> int | None:
    raw = get_setting("default_tariff_id").strip()
    return int(raw) if raw.isdigit() else None


# ---------- Баланс и списание ----------

def charge(conn, org_id: int, count: int) -> None:
    """Списать за count писем в текущей транзакции. Денег не хватает — no_balance (письма не примутся)."""
    if count <= 0:
        return
    org = conn.execute(
        """SELECT o.balance, t.price_per_1000 FROM organizations o LEFT JOIN tariffs t ON t.id = o.tariff_id
           WHERE o.id = %s FOR UPDATE OF o""", (org_id,)).fetchone()
    if org is None or org["price_per_1000"] is None or org["price_per_1000"] <= 0:
        return   # без тарифа или бесплатный тариф
    cost = (Decimal(org["price_per_1000"]) * count / 1000).quantize(Decimal("0.0001"))
    if org["balance"] < cost:
        raise DomainError("no_balance", 402)
    conn.execute("UPDATE organizations SET balance = balance - %s WHERE id = %s", (cost, org_id))
    conn.execute(
        """INSERT INTO org_ledger (org_id, kind, amount, messages, ref, note) VALUES (%s, 'charge', %s, %s, %s, 'письма')
           ON CONFLICT (org_id, kind, ref) WHERE ref <> '' DO UPDATE
           SET amount = org_ledger.amount + EXCLUDED.amount, messages = org_ledger.messages + EXCLUDED.messages,
               updated_at = NOW()""",
        (org_id, -cost, count, f"charge:{date.today().isoformat()}"))


def credit(conn, org_id: int, amount: Decimal, kind: str, ref: str = "", note: str = "") -> bool:
    """Пополнить (или ручная правка, amount может быть < 0). False — такой ref уже зачислен."""
    row = conn.execute(
        """INSERT INTO org_ledger (org_id, kind, amount, ref, note) VALUES (%s, %s, %s, %s, %s)
           ON CONFLICT (org_id, kind, ref) WHERE ref <> '' DO NOTHING RETURNING id""",
        (org_id, kind, amount, ref, note[:300])).fetchone()
    if row is None:
        return False
    conn.execute("UPDATE organizations SET balance = balance + %s WHERE id = %s", (amount, org_id))
    return True


def adjust_balance(org_id: int, amount, note: str) -> dict:
    value = money(amount)
    if value == 0:
        raise DomainError("invalid", 422)
    with pool.connection() as conn, conn.transaction():
        if conn.execute("SELECT 1 FROM organizations WHERE id = %s FOR UPDATE", (org_id,)).fetchone() is None:
            raise DomainError("not_found", 404)
        credit(conn, org_id, value, "manual", note=note or "правка из админки")
        return conn.execute("SELECT balance FROM organizations WHERE id = %s", (org_id,)).fetchone()


def billing_info(org_id: int) -> dict:
    with pool.connection() as conn:
        org = conn.execute(
            """SELECT o.balance, o.daily_limit, t.id AS tariff_id, t.name AS tariff_name, t.price_per_1000,
                      t.description AS tariff_description
               FROM organizations o LEFT JOIN tariffs t ON t.id = o.tariff_id WHERE o.id = %s""", (org_id,)).fetchone()
        if org is None:
            raise DomainError("not_found", 404)
        ledger = conn.execute(
            "SELECT id, kind, amount, messages, note, created_at, updated_at FROM org_ledger WHERE org_id = %s "
            "ORDER BY id DESC LIMIT 100", (org_id,)).fetchall()
        payments = conn.execute(
            "SELECT id, amount, status, created_at, paid_at FROM payments WHERE org_id = %s ORDER BY id DESC LIMIT 20",
            (org_id,)).fetchall()
        sent_today = conn.execute(
            "SELECT COUNT(*)::int AS n FROM messages WHERE org_id = %s AND created_at > NOW() - INTERVAL '1 day'",
            (org_id,)).fetchone()["n"]
    price = org["price_per_1000"]
    left = None
    if price and price > 0:
        left = int(Decimal(org["balance"]) * 1000 / Decimal(price))
    return {**org, "letters_left": left, "sent_today": sent_today, "ledger": ledger, "payments": payments,
            "pay_enabled": yookassa_enabled(), "topup_min": int(money(get_setting("topup_min_rub", "100") or 100))}


# ---------- ЮKassa ----------

def _shop() -> tuple[str, str]:
    return get_setting("yookassa_shop_id").strip(), decrypt_secret(get_setting("yookassa_secret_key"))


def yookassa_enabled() -> bool:
    shop, key = _shop()
    return bool(shop and key)


def _yk(method: str, path: str, body: dict | None = None, idem: str = "") -> dict:
    shop, key = _shop()
    if not (shop and key):
        raise DomainError("pay_off", 503)
    req = urllib.request.Request(_API + path, data=None if body is None else json.dumps(body).encode(), method=method)
    req.add_header("Authorization", "Basic " + base64.b64encode(f"{shop}:{key}".encode()).decode())
    req.add_header("Content-Type", "application/json")
    if idem:
        req.add_header("Idempotence-Key", idem)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:  # noqa: S310 — фиксированный адрес ЮKassa
            data = json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as exc:
        log.warning("ЮKassa %s %s → %s %s", method, path, exc.code, exc.read()[:300])
        raise DomainError("pay_failed", 502) from exc
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        log.warning("ЮKassa недоступна: %s", exc)
        raise DomainError("pay_failed", 502) from exc
    return data if isinstance(data, dict) else {}


def create_payment(org_id: int, user_id: int, amount, email: str) -> dict:
    value = money(amount)
    if value < money(get_setting("topup_min_rub", "100") or 100) or value > 1_000_000:
        raise DomainError("bad_amount", 422)
    with pool.connection() as conn:
        pay = conn.execute("INSERT INTO payments (org_id, user_id, amount) VALUES (%s, %s, %s) RETURNING id",
                           (org_id, user_id, value)).fetchone()
    amount_obj = {"value": f"{value:.2f}", "currency": "RUB"}
    body = {
        "amount": amount_obj, "capture": True,
        "confirmation": {"type": "redirect", "return_url": f"{settings.base_url}/cabinet?org={org_id}&pay={pay['id']}"},
        "description": f"Пополнение баланса Почтарь, счёт {pay['id']}",
        "metadata": {"payment_id": str(pay["id"]), "org_id": str(org_id)},
    }
    if email:
        body["receipt"] = {"customer": {"email": email}, "items": [{
            "description": "Пополнение баланса сервиса рассылок", "quantity": "1.00", "amount": amount_obj,
            "vat_code": int(get_setting("yookassa_vat_code", "1") or 1), "payment_mode": "full_payment",
            "payment_subject": "service"}]}
    try:
        res = _yk("POST", "/payments", body, idem=str(uuid.uuid5(uuid.NAMESPACE_URL, f"pochtar-pay-{pay['id']}")))
    except DomainError:
        with pool.connection() as conn:
            conn.execute("UPDATE payments SET status = 'error' WHERE id = %s", (pay["id"],))
        raise
    url = (res.get("confirmation") or {}).get("confirmation_url") or ""
    if not res.get("id") or not url:
        raise DomainError("pay_failed", 502)
    with pool.connection() as conn:
        conn.execute("UPDATE payments SET provider_id = %s, url = %s, status = 'pending' WHERE id = %s",
                     (str(res["id"]), url, pay["id"]))
    return {"id": pay["id"], "url": url}


def sync_payment(provider_id: str) -> dict:
    """Статус берём только из API ЮKassa (тело вебхука не доверяем). Зачисление идемпотентно."""
    data = _yk("GET", f"/payments/{provider_id}")
    status = str(data.get("status") or "")
    with pool.connection() as conn, conn.transaction():
        pay = conn.execute("SELECT * FROM payments WHERE provider_id = %s FOR UPDATE", (provider_id,)).fetchone()
        if pay is None:
            return {"ok": False, "reason": "unknown"}
        if status == "succeeded" and pay["status"] != "succeeded":
            paid = money((data.get("amount") or {}).get("value", 0))
            if paid != money(pay["amount"]) or (data.get("amount") or {}).get("currency") != "RUB":
                log.warning("платёж %s: сумма %s не совпала со счётом %s", provider_id, paid, pay["amount"])
                return {"ok": False, "reason": "amount_mismatch"}
            credit(conn, pay["org_id"], paid, "topup", ref=provider_id, note=f"ЮKassa, счёт {pay['id']}")
            conn.execute("UPDATE payments SET status = 'succeeded', paid_at = NOW() WHERE id = %s", (pay["id"],))
        elif status == "canceled" and pay["status"] in ("new", "pending"):
            conn.execute("UPDATE payments SET status = 'canceled' WHERE id = %s", (pay["id"],))
    return {"ok": True, "status": status}


def check_pending() -> None:
    """Расписание воркера: досверяем незакрытые платежи (если вебхук не дошёл)."""
    with pool.connection() as conn:
        rows = conn.execute(
            """SELECT provider_id FROM payments WHERE status = 'pending' AND provider_id <> ''
               AND created_at > NOW() - INTERVAL '3 days' ORDER BY id LIMIT 50""").fetchall()
    for r in rows:
        try:
            sync_payment(r["provider_id"])
        except DomainError:
            break


def check_payment_of_org(org_id: int, payment_id: int) -> dict:
    with pool.connection() as conn:
        pay = conn.execute("SELECT provider_id, status FROM payments WHERE id = %s AND org_id = %s",
                           (payment_id, org_id)).fetchone()
    if pay is None:
        raise DomainError("not_found", 404)
    if pay["provider_id"] and pay["status"] == "pending":
        sync_payment(pay["provider_id"])
    with pool.connection() as conn:
        return conn.execute("SELECT id, amount, status, paid_at FROM payments WHERE id = %s", (payment_id,)).fetchone()
