"""Служебные письма платформы (коды входа, сброс пароля, приглашения).
Уходят через наш же транзакционный поток: организация system_org_id с подтверждённым доменом system_from_email."""
import html
import logging

from app import sending
from app.config import settings
from app.errors import DomainError
from app.settings_store import get_setting

log = logging.getLogger("app.system_mail")


def _config() -> tuple[int, str] | None:
    org_id = get_setting("system_org_id").strip()
    from_email = get_setting("system_from_email").strip()
    if not org_id.isdigit() or "@" not in from_email:
        return None
    return int(org_id), from_email


def configured() -> bool:
    return _config() is not None


def send(to: str, subject: str, lines: list[str]) -> bool:
    """lines — абзацы обычного текста. False — почта не настроена или отправка отклонена (причина в логе)."""
    cfg = _config()
    if cfg is None:
        log.warning("Системная почта не настроена (system_org_id / system_from_email): письмо «%s» не отправлено", subject)
        return False
    org_id, from_email = cfg
    text = "\n\n".join(lines) + f"\n\n— {settings.app_name}"
    body = "".join(f"<p>{html.escape(line)}</p>" for line in lines)
    payload = {
        "stream": "transactional", "from": {"email": from_email, "name": settings.app_name},
        "to": [{"email": to, "name": ""}], "subject": subject, "text": text,
        "html": f'<div style="font-family:Arial,sans-serif;font-size:15px">{body}<p>— {settings.app_name}</p></div>',
        "tags": ["system"], "metadata": {"source": "system"},
    }
    try:
        res = sending.send_message({"org_id": org_id, "stream": "transactional", "allowed_domains": []}, payload,
                                   source="system")
    except DomainError as exc:
        log.warning("Системное письмо «%s» не принято: %s", subject, exc.code)
        return False
    return bool(res) and res[0]["status"] != "suppressed"


def send_code(to: str, code: str, purpose: str) -> bool:
    what = {
        "verify": "подтверждения почты", "login": "входа", "reset": "сброса пароля",
        "enable_2fa": "включения входа по коду", "admin_login": "входа в админку",
    }.get(purpose, "подтверждения")
    return send(to, f"Код {what}: {code}", [
        f"Ваш код {what}: {code}",
        "Код действует 15 минут. Если вы его не запрашивали — просто игнорируйте письмо, а лучше смените пароль.",
    ])
