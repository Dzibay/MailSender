import threading
import time


class RateLimiter:
    """Скользящее окно на ключ (обычно IP). Работает только с uvicorn --proxy-headers."""

    def __init__(self, max_hits: int, window_sec: float) -> None:
        self.max_hits, self.window = max_hits, window_sec
        self._hits: dict[str, list[float]] = {}
        self._lock = threading.Lock()

    def allow(self, key: str) -> bool:
        now = time.monotonic()
        cutoff = now - self.window
        with self._lock:
            stamps = [t for t in self._hits.get(key, []) if t > cutoff]
            if len(stamps) >= self.max_hits:
                self._hits[key] = stamps
                return False
            stamps.append(now)
            self._hits[key] = stamps
            if len(self._hits) > 4000:
                self._hits = {k: v for k, v in self._hits.items() if v and v[-1] > cutoff}
            return True
