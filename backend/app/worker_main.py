import logging
import signal
import threading

from app.db import ensure_schema, pool
from app.workers import start_workers, stop_workers

logging.basicConfig(level=logging.INFO)


def main() -> None:
    ensure_schema()
    start_workers()
    done = threading.Event()

    def _shutdown(*_):
        stop_workers()
        done.set()

    signal.signal(signal.SIGTERM, _shutdown)
    signal.signal(signal.SIGINT, _shutdown)
    done.wait()
    pool.close()


if __name__ == "__main__":
    main()
