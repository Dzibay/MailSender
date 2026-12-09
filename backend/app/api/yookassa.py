"""Вебхук ЮKassa: /api/yookassa. Телу не доверяем — статус платежа перепроверяем через API."""
import logging

from fastapi import APIRouter, Request

from app import billing

log = logging.getLogger("app.yookassa")
router = APIRouter(tags=["yookassa"])


@router.post("/yookassa")
async def webhook(request: Request) -> dict:
    try:
        body = await request.json()
        pid = str(((body or {}).get("object") or {}).get("id") or "")[:64]
    except ValueError:
        return {"ok": True}
    if pid:
        try:
            from starlette.concurrency import run_in_threadpool  # noqa: PLC0415
            await run_in_threadpool(billing.sync_payment, pid)
        except Exception as exc:  # noqa: BLE001 — ЮKassa повторит, воркер досверит
            log.warning("yookassa webhook %s: %s", pid, exc)
    return {"ok": True}
