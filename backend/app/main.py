import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.api.admin import router as admin_router
from app.api.mta import router as mta_router
from app.api.public import router as public_router
from app.api.track import router as track_router
from app.api.unsub import router as unsub_router
from app.api.web import router as web_router
from app.api.yookassa import router as yookassa_router
from app.config import settings
from app.db import ensure_schema, pool
from app.errors import DomainError

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("app.main")


# Фоновая работа целиком в сервисе worker (app.worker_main): очередь jobs + расписание.
@asynccontextmanager
async def lifespan(_app: FastAPI):
    ensure_schema()
    yield
    pool.close()


app = FastAPI(title=settings.app_name, lifespan=lifespan, docs_url=None, redoc_url=None)


@app.exception_handler(DomainError)
def domain_error(_request: Request, exc: DomainError) -> JSONResponse:
    content = {"detail": exc.code}
    if getattr(exc, "result", None) is not None:
        content["preflight"] = exc.result   # что именно не так с рассылкой
    return JSONResponse(status_code=exc.status, content=content)


@app.get("/api/health")
def health() -> dict:
    return {"status": "ok"}


app.include_router(web_router, prefix="/api")
app.include_router(admin_router, prefix="/api/admin")
app.include_router(mta_router, prefix="/api")
app.include_router(public_router, prefix="/api")
app.include_router(unsub_router, prefix="/api")
app.include_router(track_router, prefix="/api")
app.include_router(yookassa_router, prefix="/api")
