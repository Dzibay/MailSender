import logging
import os
import socket
import threading

from app import billing, clients, codes, preflight, reputation, routing, scheduling, servers, smart, stats, webhooks
from app.alerts import send_pending
from app.domains import check_all_due, check_dns
from app.sending import inject_job
from app.config import settings
from app.errors import DomainError
from app.jobs import claim, claim_schedule, complete, fail, purge_finished, requeue_stale

log = logging.getLogger("app.workers")
_stop = threading.Event()
_threads: list[threading.Thread] = []

# kind → fn(job) -> dict | None. Обработчики идемпотентны: задача может выполниться повторно.
# По этапам сюда добавятся: deliver_webhook, dnsbl_check, postmaster_pull,
# inbox_placement_send / _check, rollup_stats, create_partitions ...
HANDLERS: dict = {
    "inject_message": inject_job,
    "check_domain_dns": lambda job: {"status": check_dns(job["payload"]["domain_id"])["status"]},
    "deliver_webhook": webhooks.deliver_job,
    "install_server": servers.install_job,
}

# имя → (период, секунды; функция). Функция либо делает быструю работу, либо ставит задачи через enqueue.
SCHEDULES = {
    "send_alerts": (30, send_pending),
    "purge_jobs": (86400, purge_finished),
    "check_domains": (300, check_all_due),
    "webhooks": (10, webhooks.schedule_due),
    "check_spikes": (300, stats.check_spikes),
    "purge_old": (86400, stats.purge_old),
    "purge_codes": (86400, codes.purge_old),
    "check_ptr": (86400, routing.check_all_ptr),
    "refresh_mx": (600, smart.refresh_mx),
    "smart_analyze": (60, smart.analyze),
    "warmup_step": (86400, smart.warmup_step),
    "check_dnsbl": (3600, reputation.check_dnsbl),
    "ptr_alerts": (86400, reputation.ptr_alerts),
    "run_placement": (3600, reputation.run_placement),
    "check_placement": (300, reputation.check_placement),
    "google_postmaster": (86400, reputation.fetch_google_postmaster),
    "score_clients": (600, clients.score_all),
    "update_trust": (3600, clients.update_trust),
    "grow_limits": (86400, clients.grow_limits),
    "payments_check": (600, billing.check_pending),
    "purge_preflight": (86400, preflight.purge_old),
    "send_scheduled": (30, scheduling.release_due),
}


def run_job(job: dict, worker_id: str) -> None:
    handler = HANDLERS.get(job["kind"])
    try:
        if handler is None:
            raise DomainError("unknown_kind")
        complete(job["id"], worker_id, handler(job))
    except DomainError as exc:
        fail(job, worker_id, exc.code)
    except Exception as exc:
        log.exception("job %s (%s)", job["id"], job["kind"])
        fail(job, worker_id, "internal", str(exc))


def _runner(worker_id: str) -> None:
    while not _stop.is_set():
        try:
            job = claim(worker_id)
        except Exception:
            log.exception("claim")
            _stop.wait(5)
            continue
        if job is None:
            _stop.wait(2)
            continue
        run_job(job, worker_id)


def _scheduler() -> None:
    _stop.wait(5)
    while not _stop.is_set():
        try:
            requeue_stale()
            for name, (interval, fn) in SCHEDULES.items():
                if claim_schedule(name, interval):
                    try:
                        fn()
                    except Exception:
                        log.exception("schedule %s", name)
        except Exception:
            log.exception("scheduler")
        _stop.wait(10)


def start_workers() -> None:
    base = f"{socket.gethostname()}:{os.getpid()}"
    targets = [("scheduler", _scheduler, ())] + [
        (f"runner-{i}", _runner, (f"{base}:{i}",)) for i in range(max(1, settings.worker_concurrency))]
    for name, fn, args in targets:
        t = threading.Thread(target=fn, args=args, name=name, daemon=True)
        t.start()
        _threads.append(t)


def stop_workers(timeout: float = 20) -> None:
    _stop.set()
    for t in _threads:
        t.join(timeout=timeout)
