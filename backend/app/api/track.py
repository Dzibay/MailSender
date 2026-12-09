"""Открытия и клики: /api/o/<токен>.gif (картинка 1×1) и /api/c/<токен> (переход по ссылке).
Без авторизации — токен подписан. Сбой записи не мешает получателю: картинка и переход отдаются всегда."""
import logging

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse, Response

from app import tracking
from app.errors import DomainError

log = logging.getLogger("app.track")
router = APIRouter(tags=["tracking"])
NO_CACHE = {"Cache-Control": "no-store, no-cache, must-revalidate, max-age=0", "Pragma": "no-cache"}


def _who(request: Request) -> dict:
    return {"ua": request.headers.get("user-agent", ""), "ip": request.client.host if request.client else ""}


@router.get("/o/{token}")
def opened(token: str, request: Request) -> Response:
    try:
        tracking.record(tracking.parse_open(token[:200]), "opened", **_who(request))
    except DomainError:
        pass
    except Exception:
        log.exception("open %s", token[:40])
    return Response(content=tracking.PIXEL, media_type="image/gif", headers=NO_CACHE)


@router.get("/c/{token}")
def clicked(token: str, request: Request) -> RedirectResponse:
    public_id, url = tracking.parse_click(token[:6000])   # подпись не сошлась — 404
    try:
        tracking.record(public_id, "clicked", url=url, **_who(request))
    except Exception:
        log.exception("click %s", public_id)
    return RedirectResponse(url, status_code=302, headers=NO_CACHE)
