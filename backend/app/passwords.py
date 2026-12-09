"""Пароли пользователей: не шифруются, а хэшируются (scrypt). Ключи API и SMTP-пароли генерируем сами — им хватает sha256 (credentials.py)."""
import hashlib
import hmac
import secrets


def _scrypt(password: str, salt: str) -> str:
    return hashlib.scrypt(password.encode(), salt=salt.encode(), n=2**14, r=8, p=1, dklen=32).hex()


def hash_password(password: str) -> str:
    salt = secrets.token_hex(16)
    return f"{salt}${_scrypt(password, salt)}"


def verify_password(password: str, stored: str) -> bool:
    if "$" not in stored:
        return False
    salt, digest = stored.split("$", 1)
    return hmac.compare_digest(_scrypt(password, salt), digest)
