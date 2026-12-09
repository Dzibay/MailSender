import threading
import time

from app.config import settings
from app.db import pool

_lock = threading.Lock()
_cache: dict[str, str] | None = None
_loaded_at = 0.0
_TTL = 15.0   # backend и worker увидят изменение не позже чем через 15 с


def _all() -> dict[str, str]:
    global _cache, _loaded_at
    with _lock:
        if _cache is not None and time.monotonic() - _loaded_at < _TTL:
            return _cache
    with pool.connection() as conn:
        fresh = {r["key"]: r["value"] or "" for r in conn.execute("SELECT key, value FROM app_settings").fetchall()}
    with _lock:
        _cache, _loaded_at = fresh, time.monotonic()
        return _cache


def get_setting(key: str, default: str = "") -> str:
    return _all().get(key, default)


def set_settings(values: dict[str, str]) -> None:
    with pool.connection() as conn:
        for key, value in values.items():
            conn.execute("INSERT INTO app_settings (key, value) VALUES (%s, %s) "
                         "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value", (key, value))
    with _lock:
        if _cache is not None:
            _cache.update(values)


def setting_or_env(key: str) -> str:
    """Админка важнее .env: в .env — стартовое значение для свежей установки."""
    return get_setting(key).strip() or str(getattr(settings, key, "") or "").strip()
