class DomainError(Exception):
    """Бизнес-ошибка: короткий код в detail. Фронт переводит код в текст (ERRORS в api/http.js)."""

    def __init__(self, code: str, status: int = 400) -> None:
        super().__init__(code)
        self.code, self.status = code, status
