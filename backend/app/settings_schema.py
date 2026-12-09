"""Настройки платформы для админки: разделы, понятные подписи, тип поля и значение по умолчанию.

Значение по умолчанию совпадает с тем, что берёт код, если в app_settings пусто.
Типы: bool (1/0), int, num, text, email, url, secret (хранится зашифрованным), select (options),
org / tariff / exit (список подставляет админка). depends — поле активно, только если этот переключатель включён.
"""

F = dict  # короткая запись поля

GROUPS = [
    {"key": "access", "title": "Регистрация и вход", "icon": "lock",
     "about": "Кто может зарегистрироваться и как входить в админку.",
     "fields": [
         F(key="registration_open", type="bool", default="0", label="Открытая регистрация",
           hint="Выключено — новых клиентов заводите сами во вкладке «Клиенты»."),
         F(key="admin_email", type="email", default="", label="Почта для кода входа в админку",
           hint="Пусто — вход только по паролю. Иначе после пароля придёт код на эту почту."),
         F(key="default_tariff_id", type="tariff", default="", label="Тариф для новых клиентов",
           hint="Назначается при регистрации."),
     ]},
    {"key": "system_mail", "title": "Служебная почта", "icon": "mail",
     "about": "Коды входа, приглашения и уведомления платформы. Уходят от имени выбранного клиента "
              "через его подтверждённый домен.",
     "fields": [
         F(key="system_org_id", type="org", default="", label="От чьего имени отправлять",
           hint="Обычно — ваша собственная организация."),
         F(key="system_from_email", type="email", default="", label="Адрес отправителя",
           hint="Например no-reply@pochtar.org. Домен должен быть подтверждён у этой организации."),
     ]},
    {"key": "limits", "title": "Лимиты клиентов", "icon": "chart",
     "about": "Сколько писем в сутки можно новым клиентам и как растёт лимит у хороших.",
     "fields": [
         F(key="review_daily_limit", type="int", default="100", unit="писем/сутки",
           label="Клиент «на проверке»", hint="Пока вы не одобрили клиента."),
         F(key="client_start_limit", type="int", default="1000", unit="писем/сутки",
           label="Стартовый лимит после одобрения"),
         F(key="client_limit_growth_pct", type="num", default="50", unit="% в сутки",
           label="Рост лимита хорошего клиента"),
         F(key="client_limit_max", type="int", default="200000", unit="писем/сутки",
           label="Выше этого лимит сам не растёт"),
         F(key="client_good_score", type="num", default="90", unit="из 100",
           label="Оценка, при которой лимит растёт"),
     ]},
    {"key": "trust", "title": "Стартовые и основные пулы", "icon": "users",
     "about": "Новые и сомнительные клиенты шлют через стартовые пулы IP, проверенные — через основные. "
              "Вручную переводить — перетаскиванием во вкладке «Клиенты».",
     "fields": [
         F(key="new_client_trust", type="select", default="start", label="Куда попадают новые клиенты",
           options=[["start", "в стартовые пулы"], ["trusted", "сразу в основные"]]),
         F(key="trust_auto", type="bool", default="1", label="Переводить по рейтингу автоматически",
           hint="Закреплённых вручную клиентов не трогает."),
         F(key="trust_min_days", type="num", default="14", unit="дней", depends="trust_auto",
           label="В основные: пробыть в стартовых не меньше"),
         F(key="trust_min_delivered", type="int", default="2000", unit="писем за 30 дней", depends="trust_auto",
           label="…и доставить не меньше"),
         F(key="trust_min_score", type="num", default="90", unit="из 100", depends="trust_auto",
           label="…и оценка за 30 дней не ниже"),
         F(key="trust_drop_score", type="num", default="70", unit="из 100", depends="trust_auto",
           label="Обратно в стартовые: оценка за 7 дней ниже"),
         F(key="trust_drop_min_sent", type="int", default="100", unit="писем за 7 дней", depends="trust_auto",
           label="…если отправил не меньше", hint="Чтобы не судить по паре писем."),
     ]},
    {"key": "autopause", "title": "Автопауза", "icon": "alert",
     "about": "Платформа сама останавливает IP или клиента, когда отказов и жалоб слишком много, "
              "и присылает тревогу.",
     "fields": [
         F(key="autopause_ip_bounce_pct", type="num", default="10", unit="% за час",
           label="IP у почтового сервиса: доля отказов", hint="IP снимается только для этого сервиса."),
         F(key="autopause_ip_min_sent", type="int", default="50", unit="писем за час",
           label="…если с IP туда отправлено не меньше"),
         F(key="autopause_org_bounce_pct", type="num", default="5", unit="% за сутки",
           label="Клиент: доля жёстких отказов"),
         F(key="autopause_org_complaint_pct", type="num", default="0.3", unit="% за сутки",
           label="Клиент: доля жалоб на спам"),
         F(key="autopause_org_min_sent", type="int", default="200", unit="писем за сутки",
           label="…если клиент отправил не меньше"),
     ]},
    {"key": "delivery", "title": "Умная отправка и запасные выходы", "icon": "route",
     "about": "Реакция на ответы почтовых сервисов: блок — убираем выход у этого сервиса на время, "
              "«слишком быстро» — притормаживаем. Не принимают совсем — письмо уходит через запасной выход.",
     "fields": [
         F(key="smart_enabled", type="bool", default="1", label="Умная отправка включена"),
         F(key="smart_block_min", type="int", default="3", unit="ответов за 15 мин", depends="smart_enabled",
           label="Снять выход после блоков/«спам»"),
         F(key="smart_block_hours", type="num", default="6", unit="часов", depends="smart_enabled",
           label="…на сколько снимать"),
         F(key="smart_throttle_min", type="int", default="10", unit="ответов за 15 мин", depends="smart_enabled",
           label="Притормозить после «слишком быстро»"),
         F(key="failover_transactional", type="exit", default="spare-transactional",
           label="Запасной выход транзакционных", hint="Пусто — без запасного. Удобнее менять на схеме потоков."),
         F(key="failover_bulk", type="exit", default="spare-bulk", label="Запасной выход массовых"),
         F(key="failover_attempts", type="int", default="3", unit="отказов",
           label="Переводить на запасной после временных отказов"),
     ]},
    {"key": "warmup", "title": "Прогрев IP", "icon": "flame",
     "about": "Новый IP начинает с малого потолка писем в час и раз в сутки поднимает его, если показатели хорошие.",
     "fields": [
         F(key="warmup_auto", type="bool", default="1", label="Поднимать потолки автоматически"),
         F(key="warmup_growth_pct", type="num", default="30", unit="% в сутки", depends="warmup_auto",
           label="На сколько поднимать"),
         F(key="warmup_target_per_hour", type="int", default="1000", unit="писем в час", depends="warmup_auto",
           label="Потолок, после которого IP прогрет"),
     ]},
    {"key": "preflight", "title": "Проверка рассылок", "icon": "shield",
     "about": "Массовое письмо проверяется перед отправкой: оформление, вес, ссылки, спам-баллы.",
     "fields": [
         F(key="preflight_enabled", type="bool", default="1", label="Проверять массовые рассылки"),
         F(key="preflight_min_score", type="int", default="50", unit="из 100", depends="preflight_enabled",
           label="Не отправлять с оценкой ниже"),
         F(key="preflight_max_kb", type="int", default="500", unit="КБ", depends="preflight_enabled",
           label="Максимальный вес письма"),
         F(key="rspamd_url", type="url", default="", depends="preflight_enabled",
           label="Адрес rspamd", hint="Например http://rspamd:11333. Пусто — без проверки на спам-баллы."),
         F(key="rspamd_reject_score", type="num", default="10", unit="баллов", depends="preflight_enabled",
           label="Блокировать при спам-баллах от"),
     ]},
    {"key": "monitoring", "title": "Репутация и мониторинг", "icon": "globe",
     "about": "Проверки чёрных списков, тестовые письма в свои ящики и данные Google Postmaster.",
     "fields": [
         F(key="dnsbl_enabled", type="bool", default="1", label="Проверять IP и домены по чёрным спискам",
           hint="Раз в час."),
         F(key="placement_interval_hours", type="int", default="12", unit="часов",
           label="Проверочные письма в свои ящики — раз в", hint="0 — выключено."),
         F(key="gpt_client_id", type="text", default="", label="Google Postmaster: Client ID"),
         F(key="gpt_client_secret", type="secret", default="", label="Google Postmaster: Client secret"),
         F(key="gpt_refresh_token", type="secret", default="", label="Google Postmaster: Refresh token",
           hint="Доступ postmaster.readonly."),
     ]},
    {"key": "payments", "title": "Оплата (ЮKassa)", "icon": "wallet",
     "about": "Пополнение баланса клиентами. Ключи — в личном кабинете ЮKassa.",
     "fields": [
         F(key="yookassa_shop_id", type="text", default="", label="shopId"),
         F(key="yookassa_secret_key", type="secret", default="", label="Секретный ключ"),
         F(key="yookassa_vat_code", type="select", default="1", label="НДС в чеке", free=True,
           options=[["1", "без НДС"], ["2", "НДС 0%"], ["3", "НДС 10%"], ["4", "НДС 20%"],
                    ["5", "НДС 10/110"], ["6", "НДС 20/120"]]),
         F(key="topup_min_rub", type="int", default="100", unit="₽", label="Минимальное пополнение"),
     ]},
]

FIELDS = {f["key"]: f for g in GROUPS for f in g["fields"]}
SECRETS = {k for k, f in FIELDS.items() if f["type"] == "secret"}


def clean(key: str, value: str) -> str | None:
    """Проверка значения по типу; None — значение не подходит."""
    f, v = FIELDS[key], value.strip()[:2000]
    t = f["type"]
    if t == "bool":
        return v if v in ("0", "1") else None
    if t in ("int", "num", "org", "tariff") and v:
        try:
            n = float(v.replace(",", "."))
        except ValueError:
            return None
        if n < 0 or (t != "num" and n != int(n)):
            return None
        return str(int(n)) if t != "num" or n == int(n) else str(n)
    if t == "select":
        ok = v in [o[0] for o in f["options"]] or (f.get("free") and v.isdigit())
        return v if ok else None
    if t == "email" and v and ("@" not in v or " " in v):
        return None
    if t == "url" and v and not v.startswith(("http://", "https://")):
        return None
    return v
