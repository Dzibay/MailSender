from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


def _dotenv() -> Path | None:
    for parent in Path(__file__).resolve().parents:
        if (parent / "docker-compose.yml").is_file():
            env = parent / ".env"
            return env if env.is_file() else None
    return None


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=_dotenv(), extra="ignore")

    app_name: str = "Почтарь"
    db_host: str = "localhost"
    db_port: int = 5432
    db_name: str = "mailsender"
    db_user: str = "mailsender"
    db_password: str = "mailsender"

    site_address: str = ""        # домен веб-части без схемы, тот же, что у Caddy
    public_base_url: str = ""     # пусто — https://SITE_ADDRESS
    admin_password: str = ""
    admin_token_secret: str = ""
    admin_token_ttl_hours: int = 24 * 14   # вход в админку держится 14 дней
    admin_email: str = ""         # куда слать код входа в админку (2FA); можно задать в админке
    web_session_secret: str = ""
    web_session_ttl_days: int = 30

    token_encrypt_secret: str = ""   # Fernet: DKIM-ключи, пароли внешних маршрутов, TOTP
    worker_concurrency: int = 2

    # Почтовые узлы KumoMTA
    mta_secret: str = ""             # общий секрет backend ↔ KumoMTA (оба направления)
    mta_api_url: str = ""            # HTTP-приём KumoMTA, если узлы ещё не заведены в админке
    bounce_host: str = "bounce.pochtar.org"  # куда клиент направляет CNAME bounce.<домен>
    dkim_selector_prefix: str = "pch"

    telegram_bot_token: str = ""
    telegram_api_base: str = ""      # Cloudflare-релей, пусто — api.telegram.org
    telegram_chat_ids: str = ""

    @property
    def base_url(self) -> str:
        if self.public_base_url:
            return self.public_base_url.rstrip("/")
        return f"https://{self.site_address}" if self.site_address else "http://127.0.0.1:5190"

    @property
    def dsn(self) -> str:
        return (f"host={self.db_host} port={self.db_port} dbname={self.db_name} "
                f"user={self.db_user} password={self.db_password}")


settings = Settings()
