"""Отписка по ссылке из List-Unsubscribe: /api/u/<токен>. Без авторизации — токен подписан."""
from fastapi import APIRouter
from fastapi.responses import RedirectResponse

from app import unsubscribe

router = APIRouter(prefix="/u", tags=["unsubscribe"])


@router.get("/{token}")
def open_page(token: str) -> RedirectResponse:
    # человек открыл ссылку — показываем страницу с кнопкой (GET не отписывает: его дёргают антивирусы)
    return RedirectResponse(f"/u/{token[:80]}", status_code=303)


@router.post("/{token}")
def one_click(token: str) -> dict:
    # RFC 8058: почтовый сервис шлёт POST «List-Unsubscribe=One-Click», наша страница — тот же POST
    return unsubscribe.unsubscribe(token[:80])


@router.get("/{token}/info")
def info(token: str) -> dict:
    return unsubscribe.info(token[:80])
