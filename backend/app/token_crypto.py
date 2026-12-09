"""Шифрование секретов в БД (DKIM-ключи, пароли внешних маршрутов, TOTP).
Утечка дампа БД не должна давать доступ к ключам. Расшифровка — только в момент использования,
в логи и ответы API не попадает никогда."""
import base64
import hashlib

from cryptography.fernet import Fernet, InvalidToken

from app.config import settings


def _fernet() -> Fernet:
    if not settings.token_encrypt_secret:
        raise RuntimeError("TOKEN_ENCRYPT_SECRET не задан")
    key = base64.urlsafe_b64encode(hashlib.sha256(settings.token_encrypt_secret.encode()).digest())
    return Fernet(key)


def encrypt_secret(plain: str) -> str:
    return _fernet().encrypt(plain.encode()).decode() if plain else ""


def decrypt_secret(cipher: str) -> str:
    if not cipher:
        return ""
    try:
        return _fernet().decrypt(cipher.encode()).decode()
    except InvalidToken:
        return ""   # ключ сменили или запись битая → считаем, что секрета нет
