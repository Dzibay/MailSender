"""Серверы и схема потоков (админка, страница «Серверы и потоки»).

• Новый почтовый узел по IP: backend заходит по SSH нашим ключом (публичная часть показана в админке, приватная
  хранится зашифрованной в app_settings), ставит Docker и KumoMTA из папки mta/, пишет .env узла и регистрирует
  узел и его IP — выключенными. В работу узел попадает кнопкой «На прогрев», когда DNS и сертификат готовы.
• Схема потоков: поток (transactional / bulk) → выходы (пулы IP, внешние SMTP) с долями. Это общие правила
  routing_rules (провайдер «*», без клиента); точные правила остаются на вкладке «Правила и блоки».
  Запасной выход — свой у каждого потока: настройки failover_transactional и failover_bulk.
"""
import io
import ipaddress
import logging
import re
import threading
from datetime import date
from pathlib import Path
from urllib.parse import urlparse

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app import routing
from app.alerts import raise_alert
from app.config import settings
from app.db import pool
from app.errors import DomainError
from app.jobs import enqueue
from app.settings_store import get_setting, set_settings
from app.token_crypto import decrypt_secret, encrypt_secret

log = logging.getLogger("app.servers")

REMOTE_DIR = "/opt/pochtar-mta"
STREAMS = {"transactional": "Транзакционные", "bulk": "Массовые"}
# потоки на схеме: ключ → (уровень клиентов, поток писем); ключ совпадает с пулом по умолчанию
FLOW_STREAMS = {"start-transactional": ("start", "transactional"), "start-bulk": ("start", "bulk"),
                "transactional": ("main", "transactional"), "bulk": ("main", "bulk")}
POOL_TITLES = routing.POOL_TITLES
STEPS = [
    ("connect", "Подключение по SSH"),
    ("system", "Проверка сервера"),
    ("docker", "Установка Docker"),
    ("files", "Копирование почтового узла"),
    ("env", "Настройки узла"),
    ("start", "Запуск KumoMTA"),
    ("register", "Регистрация в платформе"),
]


def _mta_dir() -> Path:
    here = Path(__file__).resolve().parent
    for p in (here.parent / "mta", here.parent.parent / "mta"):   # в образе /app/mta, локально — корень репозитория
        if (p / "docker-compose.yml").is_file():
            return p
    raise DomainError("mta_files_missing", 500)


def root_domain() -> str:
    host = urlparse(settings.base_url).hostname or ""
    return "" if host in ("127.0.0.1", "localhost") else host


# ---------- SSH-ключ платформы ----------

def _keypair() -> tuple[str, str]:
    """(приватный OpenSSH, публичный). Создаётся один раз; advisory lock — чтобы два процесса не создали разные."""
    with pool.connection() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(770431)")
        rows = {r["key"]: r["value"] for r in conn.execute(
            "SELECT key, value FROM app_settings WHERE key IN ('ssh_private_key', 'ssh_public_key')").fetchall()}
        if rows.get("ssh_private_key") and rows.get("ssh_public_key"):
            return decrypt_secret(rows["ssh_private_key"]), rows["ssh_public_key"]
        key = Ed25519PrivateKey.generate()
        priv = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.OpenSSH,
                                 serialization.NoEncryption()).decode()
        pub = key.public_key().public_bytes(serialization.Encoding.OpenSSH,
                                            serialization.PublicFormat.OpenSSH).decode() + " pochtar-platform"
        for k, v in (("ssh_private_key", encrypt_secret(priv)), ("ssh_public_key", pub)):
            conn.execute("INSERT INTO app_settings (key, value) VALUES (%s, %s) "
                         "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value", (k, v))
    return priv, pub


def public_key() -> str:
    return _keypair()[1]


# ---------- Установки ----------

def _next_node_name(conn) -> str:
    used = {r["name"] for r in conn.execute("SELECT name FROM mta_nodes").fetchall()}
    used |= {r["node_name"] for r in conn.execute("SELECT node_name FROM server_installs").fetchall()}
    n = 1
    while f"mta{n}" in used:
        n += 1
    return f"mta{n}"


def create_install(ip: str, ssh_port: int, pool_name: str, hostname: str, title: str) -> dict:
    try:
        addr = ipaddress.ip_address(ip.strip())
    except ValueError as exc:
        raise DomainError("bad_ip", 422) from exc
    if addr.version != 4 or not addr.is_global:
        raise DomainError("bad_ip", 422)
    if pool_name not in routing.STREAM_POOLS:
        raise DomainError("invalid", 422)
    hostname = hostname.strip().lower().rstrip(".")
    if hostname and not re.fullmatch(r"[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+", hostname):
        raise DomainError("bad_hostname", 422)
    with pool.connection() as conn:
        busy = conn.execute(
            "SELECT 1 FROM server_installs WHERE ip = %s AND status IN ('queued', 'running')", (str(addr),)).fetchone()
        if busy:
            raise DomainError("install_running", 409)
        if conn.execute("SELECT 1 FROM ip_addresses WHERE ip = %s AND node_id IS NOT NULL", (str(addr),)).fetchone():
            raise DomainError("ip_taken", 409)
        node_name = _next_node_name(conn)
        if not hostname:
            if not root_domain():
                raise DomainError("bad_hostname", 422)
            hostname = f"{node_name}.{root_domain()}"
        row = conn.execute(
            """INSERT INTO server_installs (ip, ssh_port, node_name, hostname, pool, title)
               VALUES (%s, %s, %s, %s, %s, %s) RETURNING id""",
            (str(addr), ssh_port, node_name, hostname, pool_name, title.strip()[:100])).fetchone()
    _keypair()   # ключ должен существовать до первой попытки
    enqueue("install_server", {"install_id": row["id"]}, dedupe_key=f"install:{row['id']}")
    return {"id": row["id"], "node_name": node_name, "hostname": hostname}


def retry_install(install_id: int) -> None:
    with pool.connection() as conn:
        row = conn.execute(
            """UPDATE server_installs SET status = 'queued', step = '', error = '', updated_at = NOW()
               WHERE id = %s AND status IN ('failed', 'done') RETURNING id""", (install_id,)).fetchone()
    if row is None:
        raise DomainError("install_running", 409)
    enqueue("install_server", {"install_id": install_id})


def delete_install(install_id: int) -> None:
    with pool.connection() as conn:
        if conn.execute("DELETE FROM server_installs WHERE id = %s AND status IN ('failed', 'done')",
                        (install_id,)).rowcount == 0:
            raise DomainError("install_running", 409)


def _append(install_id: int, line: str, **fields) -> None:
    sets = "".join(f", {k} = %({k})s" for k in fields)
    with pool.connection() as conn:
        conn.execute(
            f"""UPDATE server_installs SET log = right(log || %(line)s || E'\\n', 20000), updated_at = NOW(){sets}
                WHERE id = %(id)s""", {"line": line, "id": install_id, **fields})


class _StepError(Exception):
    pass


def _run(cli, cmd: str, timeout: int = 900) -> str:
    _stdin, stdout, stderr = cli.exec_command(cmd, timeout=timeout)
    out = stdout.read().decode(errors="replace")
    err = stderr.read().decode(errors="replace")
    code = stdout.channel.recv_exit_status()
    if code != 0:
        raise _StepError(f"команда завершилась с кодом {code}: {(err or out).strip()[-600:]}")
    return out


def _env_text(inst: dict, backend_ip: str) -> str:
    return "\n".join([
        "# Создано платформой «Почтарь» при установке узла",
        f"MTA_NODE_NAME={inst['node_name']}",
        f"MTA_HOSTNAME={inst['hostname']}",
        "ACME_EMAIL=",
        f"POCHTAR_BACKEND_URL={settings.base_url}/api",
        f"BACKEND_IP={backend_ip}",
        f"MTA_SECRET={settings.mta_secret}",
        "MTA_IMPLICIT_TLS=0",
        "KUMO_IMAGE=ghcr.io/kumocorp/kumomta:latest",
        "MTA_TEST_SMARTHOST=",
        "",
    ])


def _keepalive(job_id: int, stop: threading.Event) -> None:
    """Установка идёт минуты: держим heartbeat задачи, чтобы воркер не счёл её зависшей."""
    while not stop.wait(30):
        try:
            with pool.connection() as conn:
                conn.execute("UPDATE jobs SET heartbeat_at = NOW() WHERE id = %s", (job_id,))
        except Exception:  # noqa: BLE001
            log.exception("heartbeat install job %s", job_id)


def install_job(job: dict) -> dict:
    install_id = int(job["payload"]["install_id"])
    with pool.connection() as conn:
        inst = conn.execute("SELECT * FROM server_installs WHERE id = %s", (install_id,)).fetchone()
    if inst is None:
        return {"skipped": True}
    stop = threading.Event()
    threading.Thread(target=_keepalive, args=(job["id"], stop), daemon=True).start()
    try:
        _install(inst)
        return {"ok": True}
    except Exception as exc:  # noqa: BLE001 — любую ошибку показываем в админке, повтор — кнопкой
        text = str(exc) if isinstance(exc, (_StepError, DomainError)) else f"{type(exc).__name__}: {exc}"
        if isinstance(exc, DomainError):
            text = exc.code
        _append(install_id, f"✗ {text}", status="failed", error=text[:1000])
        raise_alert("server_install", f"Установка узла {inst['node_name']} ({inst['ip']}) не удалась: {text[:300]}",
                    dedupe_key=f"server_install:{install_id}")
        return {"ok": False}
    finally:
        stop.set()


def _install(inst: dict) -> None:  # noqa: PLR0915 — шаги идут подряд, так читать проще
    import paramiko  # noqa: PLC0415 — нужен только воркеру

    iid = inst["id"]
    _append(iid, f"— Установка {inst['node_name']} ({inst['hostname']}) на {inst['ip']}", status="running",
            step="connect", error="")
    priv, _pub = _keypair()
    pkey = paramiko.Ed25519Key.from_private_key(io.StringIO(priv))
    cli = paramiko.SSHClient()
    cli.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    try:
        cli.connect(inst["ip"], port=inst["ssh_port"], username="root", pkey=pkey, timeout=20, banner_timeout=20,
                    auth_timeout=20, allow_agent=False, look_for_keys=False)
    except paramiko.AuthenticationException as exc:
        raise _StepError("сервер не принял наш ключ — добавьте его в /root/.ssh/authorized_keys") from exc
    except (OSError, paramiko.SSHException) as exc:
        raise _StepError(f"не удалось подключиться к {inst['ip']}:{inst['ssh_port']} — {exc}") from exc
    with cli:
        # ключ сервера: запоминаем при первом входе, дальше сверяем (защита от подмены)
        host_key = cli.get_transport().get_remote_server_key()
        fingerprint = f"{host_key.get_name()} {host_key.get_base64()}"
        if inst["host_key"] and inst["host_key"] != fingerprint:
            raise _StepError("ключ сервера изменился с прошлой установки — если сервер переустановлен, "
                             "удалите эту установку и добавьте сервер заново")
        _append(iid, "✓ Вошли по SSH", host_key=fingerprint, step="system")

        info = _run(cli, ". /etc/os-release; echo \"$PRETTY_NAME\"; nproc; "
                         "free -m | awk '/Mem:/{print $2}'; df -m / | awk 'NR==2{print $4}'; "
                         "echo \"$SSH_CONNECTION\" | awk '{print $1}'", timeout=60).splitlines()
        os_name, cpus, mem_mb, disk_mb, backend_ip = (info + [""] * 5)[:5]
        _append(iid, f"✓ {os_name}, {cpus} CPU, {mem_mb} МБ памяти, свободно {disk_mb} МБ")
        if mem_mb.isdigit() and int(mem_mb) < 900:
            _append(iid, "! Памяти меньше 1 ГБ — KumoMTA может работать нестабильно")
        ips_raw = _run(cli, "ip -4 -o addr show scope global | awk '{print $4}' | cut -d/ -f1", timeout=60)
        found = []
        for line in ips_raw.split():
            try:
                if ipaddress.ip_address(line).is_global:
                    found.append(line)
            except ValueError:
                continue
        ips = [inst["ip"]] + [x for x in found if x != inst["ip"]]
        if len(ips) > 1:
            _append(iid, f"✓ На сервере ещё IP: {', '.join(ips[1:])}")
        if not backend_ip:
            raise _StepError("не удалось узнать IP платформы для доступа к узлу")

        _append(iid, "… Docker (если нет — ставим, 1–3 минуты)", step="docker")
        _run(cli, "if ! command -v docker >/dev/null 2>&1; then "
                  "(command -v curl >/dev/null 2>&1 || (apt-get update -qq && apt-get install -y -qq curl)) && "
                  "curl -fsSL https://get.docker.com | sh; fi; docker compose version", timeout=900)
        _append(iid, "✓ Docker готов", step="files")

        base = _mta_dir()
        with cli.open_sftp() as sftp:
            _run(cli, f"mkdir -p {REMOTE_DIR}/policy", timeout=30)
            for rel in ("docker-compose.yml", "Caddyfile", ".env.example"):
                sftp.put(str(base / rel), f"{REMOTE_DIR}/{rel}")
            for f in sorted((base / "policy").iterdir()):
                if f.is_file():
                    sftp.put(str(f), f"{REMOTE_DIR}/policy/{f.name}")
            _append(iid, f"✓ Файлы узла в {REMOTE_DIR}", step="env")
            has_env = _run(cli, f"test -f {REMOTE_DIR}/.env && echo yes || echo no", timeout=30).strip() == "yes"
            if has_env:
                _append(iid, "✓ .env узла уже есть — оставили как есть")
            else:
                with sftp.open(f"{REMOTE_DIR}/.env", "w") as fh:
                    fh.write(_env_text(inst, backend_ip))
                _run(cli, f"chmod 600 {REMOTE_DIR}/.env", timeout=30)
                _append(iid, "✓ Записали .env узла")

        # входящие порты, если на сервере включён ufw
        _run(cli, "if command -v ufw >/dev/null 2>&1 && ufw status | grep -q 'Status: active'; then "
                  "for p in 25 80 443 465 587 8443; do ufw allow $p/tcp >/dev/null; done; fi", timeout=60)
        _append(iid, "… Запуск KumoMTA и Caddy (скачивание образов)", step="start")
        _run(cli, f"cd {REMOTE_DIR} && docker compose pull -q && docker compose up -d", timeout=1200)
        _append(iid, "✓ Узел запущен", step="register")

    with pool.connection() as conn:
        node = conn.execute(
            """INSERT INTO mta_nodes (name, api_url, enabled) VALUES (%s, %s, FALSE)
               ON CONFLICT (name) DO UPDATE SET api_url = EXCLUDED.api_url RETURNING id""",
            (inst["node_name"], f"https://{inst['hostname']}:8443")).fetchone()
        pool_id = conn.execute("SELECT id FROM ip_pools WHERE name = %s", (inst["pool"],)).fetchone()["id"]
        root = inst["hostname"].split(".", 1)[1] if "." in inst["hostname"] else inst["hostname"]
        for k, ip in enumerate(ips):
            ptr = inst["hostname"] if k == 0 else f"{inst['node_name']}-{k + 1}.{root}"
            conn.execute(
                """INSERT INTO ip_addresses (ip, node_id, pool_id, ptr_name, status, weight)
                   VALUES (%s, %s, %s, %s, 'paused', 10)
                   ON CONFLICT (ip) DO UPDATE SET node_id = EXCLUDED.node_id
                   WHERE ip_addresses.node_id IS NULL""",
                (ip, node["id"], pool_id, ptr))
        conn.execute("UPDATE server_installs SET node_id = %s WHERE id = %s", (node["id"], iid))
    _append(iid, "✓ Готово. Пропишите DNS (подсказки на странице), затем нажмите «На прогрев».",
            status="done", step="", finished_at=_now_sql())


def _now_sql():
    from datetime import datetime, timezone  # noqa: PLC0415
    return datetime.now(timezone.utc)


def dns_hints(inst: dict, ips: list[dict]) -> list[dict]:
    root = inst["hostname"].split(".", 1)[1] if "." in inst["hostname"] else ""
    own = [a for a in ips if a.get("node_id") == inst.get("node_id")] if inst.get("node_id") else []
    pairs = [(a["ip"], a["ptr_name"]) for a in own] or [(inst["ip"], inst["hostname"])]
    hints = []
    for ip, name in pairs:
        hints.append({"kind": "A", "where": "DNS домена " + (root or "платформы"), "name": name, "value": ip})
        hints.append({"kind": "PTR", "where": "панель хостинга сервера (обратная зона)", "name": ip, "value": name})
    if root:
        hints.append({"kind": "SPF", "where": f"TXT bounce.{root}", "name": f"bounce.{root}",
                      "value": "добавить " + " ".join(f"ip4:{ip}" for ip, _ in pairs) + " перед -all"})
    return hints


def check_dns(install_id: int) -> dict:
    import socket  # noqa: PLC0415
    with pool.connection() as conn:
        inst = conn.execute("SELECT * FROM server_installs WHERE id = %s", (install_id,)).fetchone()
        if inst is None:
            raise DomainError("not_found", 404)
        ips = conn.execute("SELECT ip, ptr_name, node_id FROM ip_addresses WHERE node_id = %s",
                           (inst["node_id"],)).fetchall() if inst["node_id"] else []
    result = []
    for ip, name in ([(a["ip"], a["ptr_name"]) for a in ips] or [(inst["ip"], inst["hostname"])]):
        try:
            a_ok = ip in {i[4][0] for i in socket.getaddrinfo(name, None, socket.AF_INET)}
        except OSError:
            a_ok = False
        try:
            ptr_ok = socket.gethostbyaddr(ip)[0].lower().rstrip(".") == name
        except OSError:
            ptr_ok = False
        result.append({"ip": ip, "name": name, "a_ok": a_ok, "ptr_ok": ptr_ok})
    return {"items": result, "ok": all(r["a_ok"] and r["ptr_ok"] for r in result)}


def start_warmup(node_id: int, force: bool = False) -> dict:
    """«На прогрев»: узел включается, его IP на паузе переходят в «прогрев» (потолки прогрева — сами)."""
    with pool.connection() as conn:
        node = conn.execute("SELECT id, name, api_url, last_seen_at FROM mta_nodes WHERE id = %s",
                            (node_id,)).fetchone()
    if node is None:
        raise DomainError("not_found", 404)
    if not force:
        routing._kumo(node["api_url"], "GET", "/metrics.json")   # node_unreachable, если HTTPS-вход ещё не готов
    with pool.connection() as conn:
        conn.execute("UPDATE mta_nodes SET enabled = TRUE WHERE id = %s", (node_id,))
        n = conn.execute(
            """UPDATE ip_addresses SET status = 'warmup', warmup_started_at = CURRENT_DATE
               WHERE node_id = %s AND status = 'paused'""", (node_id,)).rowcount
    return {"ips": n}


def set_ip_pool(ip_id: int, pool_name: str) -> None:
    with pool.connection() as conn:
        row = conn.execute("SELECT id FROM ip_pools WHERE name = %s", (pool_name,)).fetchone()
        if row is None:
            raise DomainError("invalid", 422)
        if conn.execute("UPDATE ip_addresses SET pool_id = %s WHERE id = %s", (row["id"], ip_id)).rowcount == 0:
            raise DomainError("not_found", 404)


def set_node_owner(node_id: int, org_id: int | None) -> None:
    """Личный сервер: все IP узла — только для писем этого клиента. None — сервер снова общий."""
    with pool.connection() as conn:
        if org_id and conn.execute("SELECT 1 FROM organizations WHERE id = %s", (org_id,)).fetchone() is None:
            raise DomainError("not_found", 404)
        if conn.execute("UPDATE mta_nodes SET org_id = %s WHERE id = %s", (org_id, node_id)).rowcount == 0:
            raise DomainError("not_found", 404)


# ---------- Данные страницы ----------

def _warm_day(d) -> int | None:
    return (date.today() - d).days + 1 if d else None


def servers_page() -> dict:
    with pool.connection() as conn:
        nodes = conn.execute(
            """SELECT n.id, n.name, n.api_url, n.enabled, n.version, n.last_seen_at, n.org_id, o.name AS org_name
               FROM mta_nodes n LEFT JOIN organizations o ON o.id = n.org_id ORDER BY n.id""").fetchall()
        orgs = conn.execute("SELECT id, name FROM organizations ORDER BY name").fetchall()
        ips = conn.execute(
            """SELECT a.id, a.ip, a.ptr_name, a.status, a.weight, a.warmup_started_at, a.ptr_ok, a.node_id,
                      p.name AS pool FROM ip_addresses a LEFT JOIN ip_pools p ON p.id = a.pool_id
               WHERE a.status <> 'retired' ORDER BY a.id""").fetchall()
        installs = conn.execute(
            """SELECT id, ip, ssh_port, node_name, hostname, pool, title, status, step, log, error, node_id,
                      created_at, updated_at, finished_at FROM server_installs ORDER BY id DESC LIMIT 50""").fetchall()
    for a in ips:
        a["warm_day"] = _warm_day(a["warmup_started_at"]) if a["status"] == "warmup" else None
    for inst in installs:
        inst["dns"] = dns_hints(inst, ips)
    return {"public_key": public_key(), "nodes": nodes, "ips": ips, "installs": installs, "steps": STEPS,
            "root_domain": root_domain(), "pools": list(routing.STREAM_POOLS), "orgs": orgs}


def flow() -> dict:
    """Схема: четыре потока (стартовые и основные × транзакционные и массовые) → выходы.
    Доли — из общего правила потока; нет правила — весь поток в свой пул (стартовые — в стартовый)."""
    with pool.connection() as conn:
        rules = conn.execute(
            """SELECT id, stream, trust, exits, enabled FROM routing_rules
               WHERE provider = '*' AND org_id IS NULL AND stream IN ('transactional', 'bulk')
               ORDER BY enabled DESC, id""").fetchall()
        precise = conn.execute(
            "SELECT COUNT(*)::int AS n FROM routing_rules WHERE enabled AND (provider <> '*' OR org_id IS NOT NULL)"
        ).fetchone()["n"]
        own_sql = "SELECT org_id FROM mta_nodes WHERE org_id IS NOT NULL"
        # клиенты по уровню (кроме клиентов с личным сервером — их письма идут мимо этих потоков)
        tier_clients = {r["tier"]: r["n"] for r in conn.execute(
            f"""SELECT CASE WHEN trust = 'trusted' THEN 'main' ELSE 'start' END AS tier, COUNT(*)::int AS n
                FROM organizations WHERE status <> 'deleted' AND id NOT IN ({own_sql}) GROUP BY 1""").fetchall()}
        # письма по уровню клиента (текущему) и потоку: за час, сегодня, неделю; сколько клиентов писали за неделю
        counts = {(r["tier"], r["stream"]): r for r in conn.execute(
            f"""SELECT CASE WHEN o.trust = 'trusted' THEN 'main' ELSE 'start' END AS tier, m.stream,
                       COUNT(*) FILTER (WHERE m.created_at > NOW() - INTERVAL '1 hour')::int AS hour,
                       COUNT(*) FILTER (WHERE m.created_at >= date_trunc('day', NOW()))::int AS today,
                       COUNT(*)::int AS week, COUNT(DISTINCT m.org_id)::int AS senders
                FROM messages m JOIN organizations o ON o.id = m.org_id
                WHERE m.created_at > NOW() - INTERVAL '7 days' AND m.org_id NOT IN ({own_sql})
                GROUP BY 1, 2""").fetchall()}
        ips = conn.execute(
            """SELECT a.id, a.ip, a.status, a.weight, a.warmup_started_at, a.ptr_ok, n.name AS node,
                      CASE WHEN n.org_id IS NOT NULL THEN 'own-' || n.org_id ELSE p.name END AS pool
               FROM ip_addresses a LEFT JOIN mta_nodes n ON n.id = a.node_id LEFT JOIN ip_pools p ON p.id = a.pool_id
               WHERE a.status <> 'retired' ORDER BY a.id""").fetchall()
        owners = conn.execute(
            """SELECT o.id, o.name, o.own_fallback, array_agg(n.name ORDER BY n.id) AS nodes
               FROM mta_nodes n JOIN organizations o ON o.id = n.org_id GROUP BY o.id ORDER BY o.id""").fetchall()
        ext = conn.execute(
            """SELECT id, name, title, host, port, enabled, daily_limit, last_check_ok FROM external_routes
               ORDER BY priority, id""").fetchall()
        hour = {r["egress"]: r["n"] for r in conn.execute(
            """SELECT egress, COUNT(*)::int AS n FROM message_events
               WHERE occurred_at > NOW() - INTERVAL '1 hour' AND egress <> ''
                 AND type IN ('delivered', 'bounced', 'deferred') GROUP BY egress""").fetchall()}
        blocks = conn.execute(
            "SELECT exit, provider, kind FROM exit_blocks WHERE until > NOW() AND lifted_at IS NULL").fetchall()
    blocked = {}
    for b in blocks:
        blocked.setdefault(b["exit"], []).append({"provider": b["provider"], "kind": b["kind"]})

    streams = []
    for key, (tier, stream) in FLOW_STREAMS.items():
        trust = "start" if tier == "start" else "*"
        rule = next((r for r in rules if r["stream"] == stream and r["trust"] == trust and r["enabled"]), None)
        links = [{"exit": x["exit"], "weight": int(x.get("weight") or 0)} for x in rule["exits"]] if rule \
            else [{"exit": key, "weight": 100}]
        c = counts.get((tier, stream)) or {}
        streams.append({"key": key, "tier": tier, "stream": stream,
                        "title": f"{'Стартовые' if tier == 'start' else 'Основные'} · {STREAMS[stream].lower()}",
                        "rule_id": rule["id"] if rule else None, "implicit": rule is None, "links": links,
                        "clients": tier_clients.get(tier, 0), "senders": c.get("senders", 0),
                        "per_hour": c.get("hour", 0), "today": c.get("today", 0), "week": c.get("week", 0)})

    exits = []
    pools = [(name, POOL_TITLES.get(name, name), None) for name in routing.STREAM_POOLS]
    pools += [(routing.own_exit(o["id"]), f"Личный: {o['name']}", o) for o in owners]
    for name, title, owner in pools:
        members = [a for a in ips if a["pool"] == name]
        for a in members:
            a["exit"] = routing.ip_exit(a["ip"])
            a["warm_day"] = _warm_day(a["warmup_started_at"]) if a["status"] == "warmup" else None
            a["hour"] = hour.get(a["exit"], 0)
            a["blocks"] = blocked.get(a["exit"], [])
        live = [a for a in members if a["status"] in ("warmup", "active")]
        item = {"exit": name, "kind": "own" if owner else "pool", "title": title, "ips": members,
                "status": "active" if live else "empty", "hour": sum(a["hour"] for a in members),
                "blocks": blocked.get(name, [])}
        if owner:
            item.update(org_id=owner["id"], org_name=owner["name"], fallback=owner["own_fallback"],
                        nodes=owner["nodes"])
        exits.append(item)
    for e in ext:
        name = "ext-" + e["name"]
        exits.append({"exit": name, "kind": "ext", "id": e["id"], "title": e["title"] or e["name"],
                      "host": f"{e['host']}:{e['port']}", "status": "active" if e["enabled"] else "paused",
                      "daily_limit": e["daily_limit"], "check_ok": e["last_check_ok"], "hour": hour.get(name, 0),
                      "blocks": blocked.get(name, [])})
    failover = {k: get_setting(f"failover_{k}", f"spare-{k}").strip() for k in STREAMS}
    return {"streams": streams, "exits": exits, "failover": failover, "precise_rules": precise}


def save_stream_links(key: str, links: list[dict]) -> dict:
    """key — поток схемы: transactional, bulk (основные) или start-transactional, start-bulk (стартовые)."""
    if key not in FLOW_STREAMS:
        raise DomainError("invalid", 422)
    tier, stream = FLOW_STREAMS[key]
    trust = "start" if tier == "start" else "*"
    with pool.connection() as conn:
        rule = conn.execute(
            """SELECT id, note FROM routing_rules WHERE provider = '*' AND org_id IS NULL AND stream = %s
                 AND trust = %s ORDER BY enabled DESC, id LIMIT 1""", (stream, trust)).fetchone()
    return routing.save_rule(rule["id"] if rule else None, stream, "*", None, links, True,
                             rule["note"] if rule else "схема потоков", trust)


def set_failover(stream: str, exit_name: str) -> None:
    if stream not in STREAMS:
        raise DomainError("invalid", 422)
    if exit_name:
        with pool.connection() as conn:
            if exit_name not in routing.known_exits(conn):
                raise DomainError("unknown_exit", 422)
            if exit_name in routing.owned_exits(conn):   # запасной выход общий для всех — не личный сервер
                raise DomainError("exit_not_for_org", 422)
    set_settings({f"failover_{stream}": exit_name})


# ---------- Главная админки ----------

def dashboard() -> dict:
    with pool.connection() as conn:
        today = conn.execute(
            """SELECT COALESCE(SUM(accepted), 0)::int AS accepted, COALESCE(SUM(delivered), 0)::int AS delivered,
                      COALESCE(SUM(bounced), 0)::int AS bounced, COALESCE(SUM(failed), 0)::int AS failed,
                      COALESCE(SUM(deferred), 0)::int AS deferred, COALESCE(SUM(complained), 0)::int AS complained
               FROM stats_hourly WHERE hour >= date_trunc('day', NOW())""").fetchone()
        yesterday = conn.execute(
            """SELECT COALESCE(SUM(accepted), 0)::int AS accepted FROM stats_hourly
               WHERE hour >= date_trunc('day', NOW()) - INTERVAL '1 day'
                 AND hour < NOW() - INTERVAL '1 day'""").fetchone()
        money = conn.execute(
            """SELECT (SELECT COALESCE(SUM(amount), 0) FROM payments
                       WHERE status = 'succeeded' AND paid_at >= date_trunc('day', NOW()))::float AS paid,
                      (SELECT COALESCE(-SUM(amount), 0) FROM org_ledger
                       WHERE kind = 'charge' AND created_at >= date_trunc('day', NOW()))::float AS charged""").fetchone()
        alerts = conn.execute(
            """SELECT id, level, kind, text, created_at FROM alerts WHERE resolved_at IS NULL
               ORDER BY CASE level WHEN 'critical' THEN 0 WHEN 'warning' THEN 1 ELSE 2 END, id DESC LIMIT 30"""
        ).fetchall()
        warm = conn.execute(
            """SELECT a.id, a.ip, a.warmup_started_at, a.ptr_ok, n.name AS node, p.name AS pool
               FROM ip_addresses a LEFT JOIN mta_nodes n ON n.id = a.node_id LEFT JOIN ip_pools p ON p.id = a.pool_id
               WHERE a.status = 'warmup' ORDER BY a.warmup_started_at NULLS LAST, a.id""").fetchall()
        limits = conn.execute("SELECT ip_id, provider, max_per_hour FROM warmup_limits").fetchall()
        sent_today = {r["egress"]: r["n"] for r in conn.execute(
            """SELECT egress, COUNT(*)::int AS n FROM message_events
               WHERE occurred_at > date_trunc('day', NOW()) AND egress LIKE 'ip-%%' AND type = 'delivered'
               GROUP BY egress""").fetchall()}
        counts = conn.execute(
            """SELECT (SELECT COUNT(*) FROM organizations)::int AS orgs,
                      (SELECT COUNT(*) FROM mta_nodes WHERE enabled)::int AS nodes,
                      (SELECT COUNT(*) FROM mta_nodes WHERE enabled
                          AND last_seen_at > NOW() - INTERVAL '3 minutes')::int AS nodes_alive,
                      (SELECT COUNT(*) FROM ip_addresses WHERE status IN ('warmup', 'active'))::int AS ips"""
        ).fetchone()
    try:
        target = int(get_setting("warmup_target_per_hour", "1000"))
    except ValueError:
        target = 1000
    common = {r["provider"]: r["max_per_hour"] for r in limits if r["ip_id"] is None}
    warmup = []
    for a in warm:
        caps = {**common, **{r["provider"]: r["max_per_hour"] for r in limits if r["ip_id"] == a["id"]}}
        low = min(caps.values()) if caps else 0
        warmup.append({**a, "day": _warm_day(a["warmup_started_at"]), "caps": caps,
                       "progress": min(round(low * 100 / target), 100) if target else 0,
                       "sent_today": sent_today.get(routing.ip_exit(a["ip"]), 0)})
    return {"today": today, "yesterday_accepted": yesterday["accepted"], "money": money, "alerts": alerts,
            "warmup": warmup, "warmup_target": target, "counts": counts, "flow": flow()}


def resolve_alert(alert_id: int) -> None:
    with pool.connection() as conn:
        if conn.execute("UPDATE alerts SET resolved_at = NOW() WHERE id = %s AND resolved_at IS NULL",
                        (alert_id,)).rowcount == 0:
            raise DomainError("not_found", 404)
