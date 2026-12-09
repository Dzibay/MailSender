-- Идемпотентно: initdb при первом старте и ensure_schema() при каждом старте backend.
-- CREATE TABLE — целевая форма; ALTER ADD COLUMN IF NOT EXISTS — апгрейд живых баз.
-- Таблицы добавляются по этапам — модель данных в docs/plan.md.

-- ---------- Пользователи и организации ----------
CREATE TABLE IF NOT EXISTS users (
    id               BIGSERIAL PRIMARY KEY,
    email            TEXT NOT NULL,
    password_hash    TEXT NOT NULL DEFAULT '',     -- salt$scrypt
    email_verified_at TIMESTAMPTZ,
    totp_secret_enc  TEXT NOT NULL DEFAULT '',     -- 2FA: секрет TOTP, зашифрован Fernet
    totp_enabled_at  TIMESTAMPTZ,
    session_mark     TEXT NOT NULL DEFAULT '',     -- смена = выход со всех устройств
    blocked_at       TIMESTAMPTZ,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_users_email ON users (lower(email));

CREATE TABLE IF NOT EXISTS organizations (
    id          BIGSERIAL PRIMARY KEY,
    name        TEXT NOT NULL,
    status      TEXT NOT NULL DEFAULT 'review',   -- review | active | paused | blocked
    paused_reason TEXT NOT NULL DEFAULT '',
    daily_limit INT NOT NULL DEFAULT 1000,        -- лимит писем в сутки, растёт после проверки
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS org_members (
    org_id     BIGINT NOT NULL REFERENCES organizations (id) ON DELETE CASCADE,
    user_id    BIGINT NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    role       TEXT NOT NULL DEFAULT 'member',    -- owner | admin | developer | viewer
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (org_id, user_id)
);
CREATE INDEX IF NOT EXISTS idx_org_members_user ON org_members (user_id);

-- ---------- Настройки платформы (редактируются в админке) ----------
CREATE TABLE IF NOT EXISTS app_settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL DEFAULT ''
);
INSERT INTO app_settings (key, value) VALUES ('registration_open', '0') ON CONFLICT (key) DO NOTHING;

-- ---------- Журнал действий админов ----------
CREATE TABLE IF NOT EXISTS admin_audit (
    id         BIGSERIAL PRIMARY KEY,
    actor      TEXT NOT NULL DEFAULT 'admin',
    action     TEXT NOT NULL,
    target     TEXT NOT NULL DEFAULT '',
    details    JSONB NOT NULL DEFAULT '{}'::jsonb,
    ip         TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_admin_audit_created ON admin_audit (created_at DESC);

-- ---------- Тревоги в Telegram ----------
CREATE TABLE IF NOT EXISTS telegram_recipients (
    id         BIGSERIAL PRIMARY KEY,
    chat_id    TEXT NOT NULL UNIQUE,
    name       TEXT NOT NULL DEFAULT '',
    enabled    BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS alerts (
    id          BIGSERIAL PRIMARY KEY,
    level       TEXT NOT NULL DEFAULT 'warning',  -- info | warning | critical
    kind        TEXT NOT NULL,                    -- ip_blocked, blacklisted, inbox_drop, client_paused ...
    dedupe_key  TEXT NOT NULL DEFAULT '',         -- одна открытая тревога на ключ
    text        TEXT NOT NULL,
    sent_at     TIMESTAMPTZ,
    resolved_at TIMESTAMPTZ,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_alerts_open ON alerts (dedupe_key)
    WHERE dedupe_key <> '' AND resolved_at IS NULL;
CREATE INDEX IF NOT EXISTS idx_alerts_unsent ON alerts (created_at) WHERE sent_at IS NULL;

-- ---------- Очередь задач воркера ----------
CREATE TABLE IF NOT EXISTS jobs (
    id           BIGSERIAL PRIMARY KEY,
    kind         TEXT NOT NULL,
    payload      JSONB NOT NULL DEFAULT '{}'::jsonb,
    org_id       BIGINT,
    status       TEXT NOT NULL DEFAULT 'queued',  -- queued | running | done | error
    priority     SMALLINT NOT NULL DEFAULT 5,     -- меньше = раньше
    attempts     INT NOT NULL DEFAULT 0,
    max_attempts INT NOT NULL DEFAULT 5,
    run_after    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    locked_by    TEXT NOT NULL DEFAULT '',
    heartbeat_at TIMESTAMPTZ,
    progress     JSONB NOT NULL DEFAULT '{}'::jsonb,
    result       JSONB,
    error_code   TEXT NOT NULL DEFAULT '',
    error        TEXT NOT NULL DEFAULT '',
    dedupe_key   TEXT,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    started_at   TIMESTAMPTZ,
    finished_at  TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_jobs_queue ON jobs (priority, run_after, id) WHERE status = 'queued';
CREATE INDEX IF NOT EXISTS idx_jobs_running ON jobs (heartbeat_at) WHERE status = 'running';
CREATE UNIQUE INDEX IF NOT EXISTS uq_jobs_dedupe ON jobs (dedupe_key)
    WHERE dedupe_key IS NOT NULL AND status IN ('queued', 'running');

CREATE TABLE IF NOT EXISTS job_schedules (
    name        TEXT PRIMARY KEY,
    last_run_at TIMESTAMPTZ NOT NULL
);

-- =====================================================================
-- Этап 1. Ядро отправки
-- =====================================================================

-- ---------- Домены отправки и DKIM ----------
CREATE TABLE IF NOT EXISTS sending_domains (
    id           BIGSERIAL PRIMARY KEY,
    org_id       BIGINT NOT NULL REFERENCES organizations (id) ON DELETE CASCADE,
    domain       TEXT NOT NULL,                     -- brand.ru (адрес отправителя no-reply@brand.ru)
    bounce_host  TEXT NOT NULL DEFAULT '',          -- bounce.brand.ru → CNAME на bounce-домен платформы
    status       TEXT NOT NULL DEFAULT 'pending',   -- pending | verified | failed
    checks       JSONB NOT NULL DEFAULT '{}'::jsonb, -- {dkim:{ok,found}, return_path:{...}, spf:{...}, dmarc:{...}}
    checked_at   TIMESTAMPTZ,
    verified_at  TIMESTAMPTZ,
    manual_verified BOOLEAN NOT NULL DEFAULT FALSE,  -- админ подтвердил вручную (журнал действий)
    created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_sending_domains_domain ON sending_domains (lower(domain));
CREATE INDEX IF NOT EXISTS idx_sending_domains_org ON sending_domains (org_id);

CREATE TABLE IF NOT EXISTS dkim_keys (
    id              BIGSERIAL PRIMARY KEY,
    domain_id       BIGINT NOT NULL REFERENCES sending_domains (id) ON DELETE CASCADE,
    selector        TEXT NOT NULL,                  -- pch202612
    private_key_enc TEXT NOT NULL,                  -- PEM, зашифрован Fernet
    public_key      TEXT NOT NULL,                  -- base64 для TXT p=
    status          TEXT NOT NULL DEFAULT 'active', -- active | next | retired (ротация)
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_dkim_keys_selector ON dkim_keys (domain_id, selector);
CREATE UNIQUE INDEX IF NOT EXISTS uq_dkim_keys_active ON dkim_keys (domain_id) WHERE status = 'active';

-- ---------- Доступы: SMTP-учётки и ключи API (храним только хэши) ----------
CREATE TABLE IF NOT EXISTS smtp_credentials (
    id              BIGSERIAL PRIMARY KEY,
    org_id          BIGINT NOT NULL REFERENCES organizations (id) ON DELETE CASCADE,
    name            TEXT NOT NULL DEFAULT '',
    username        TEXT NOT NULL,
    secret_hash     TEXT NOT NULL,                  -- sha256 от сгенерированного пароля
    stream          TEXT NOT NULL DEFAULT 'transactional', -- transactional | bulk
    allowed_domains TEXT[] NOT NULL DEFAULT '{}',   -- пусто — любые проверенные домены клиента
    last_used_at    TIMESTAMPTZ,
    last_ip         TEXT NOT NULL DEFAULT '',
    disabled_at     TIMESTAMPTZ,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_smtp_credentials_username ON smtp_credentials (lower(username));
CREATE INDEX IF NOT EXISTS idx_smtp_credentials_org ON smtp_credentials (org_id);

CREATE TABLE IF NOT EXISTS api_keys (
    id              BIGSERIAL PRIMARY KEY,
    org_id          BIGINT NOT NULL REFERENCES organizations (id) ON DELETE CASCADE,
    name            TEXT NOT NULL DEFAULT '',
    prefix          TEXT NOT NULL,                  -- видимая часть ключа, по ней ищем
    secret_hash     TEXT NOT NULL,                  -- sha256 полного ключа
    stream          TEXT NOT NULL DEFAULT 'transactional',
    scopes          TEXT[] NOT NULL DEFAULT '{send}', -- send | read | manage
    allowed_domains TEXT[] NOT NULL DEFAULT '{}',
    last_used_at    TIMESTAMPTZ,
    last_ip         TEXT NOT NULL DEFAULT '',
    revoked_at      TIMESTAMPTZ,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_api_keys_prefix ON api_keys (prefix);
CREATE INDEX IF NOT EXISTS idx_api_keys_org ON api_keys (org_id);

-- ---------- Письма и события ----------
-- Одна строка = одно письмо одному получателю. Разбивка по месяцам — когда объём вырастет (этап 2+).
CREATE TABLE IF NOT EXISTS messages (
    id              BIGSERIAL PRIMARY KEY,
    public_id       TEXT NOT NULL,                  -- msg_… — отдаём клиенту
    org_id          BIGINT NOT NULL REFERENCES organizations (id) ON DELETE CASCADE,
    stream          TEXT NOT NULL DEFAULT 'transactional',
    source          TEXT NOT NULL DEFAULT 'api',    -- api | smtp | test
    api_key_id      BIGINT,
    smtp_credential_id BIGINT,
    idempotency_key TEXT NOT NULL DEFAULT '',
    from_email      TEXT NOT NULL DEFAULT '',
    from_domain     TEXT NOT NULL DEFAULT '',
    to_email        TEXT NOT NULL,
    to_domain       TEXT NOT NULL DEFAULT '',
    subject         TEXT NOT NULL DEFAULT '',
    tags            TEXT[] NOT NULL DEFAULT '{}',
    metadata        JSONB NOT NULL DEFAULT '{}'::jsonb,
    status          TEXT NOT NULL DEFAULT 'queued', -- queued | sent | deferred | delivered | bounced | failed
    mta_id          TEXT NOT NULL DEFAULT '',       -- id письма в KumoMTA
    mta_node        TEXT NOT NULL DEFAULT '',
    egress          TEXT NOT NULL DEFAULT '',       -- через какой выход ушло (IP / маршрут)
    attempts        INT NOT NULL DEFAULT 0,
    last_response   TEXT NOT NULL DEFAULT '',
    bounce_class    TEXT NOT NULL DEFAULT '',
    size_bytes      INT NOT NULL DEFAULT 0,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    injected_at     TIMESTAMPTZ,
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_messages_public ON messages (public_id);
CREATE INDEX IF NOT EXISTS idx_messages_org_created ON messages (org_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_messages_org_to ON messages (org_id, lower(to_email));
CREATE INDEX IF NOT EXISTS idx_messages_mta ON messages (mta_id) WHERE mta_id <> '';
CREATE INDEX IF NOT EXISTS idx_messages_tags ON messages USING GIN (tags);
CREATE UNIQUE INDEX IF NOT EXISTS uq_messages_idempotency ON messages (org_id, idempotency_key, lower(to_email))
    WHERE idempotency_key <> '';

-- Сырое письмо (RFC 822, zlib) — для повторной передачи в MTA и просмотра. Срок хранения — 30 дней.
CREATE TABLE IF NOT EXISTS message_bodies (
    message_id BIGINT PRIMARY KEY REFERENCES messages (id) ON DELETE CASCADE,
    raw        BYTEA NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS message_events (
    id          BIGSERIAL PRIMARY KEY,
    message_id  BIGINT NOT NULL REFERENCES messages (id) ON DELETE CASCADE,
    org_id      BIGINT NOT NULL,
    type        TEXT NOT NULL,                      -- accepted | injected | delivered | deferred | bounced | failed ...
    response    TEXT NOT NULL DEFAULT '',
    smtp_code   INT,
    egress      TEXT NOT NULL DEFAULT '',
    peer        TEXT NOT NULL DEFAULT '',           -- MX получателя
    details     JSONB NOT NULL DEFAULT '{}'::jsonb,
    occurred_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_message_events_message ON message_events (message_id, occurred_at);
CREATE INDEX IF NOT EXISTS idx_message_events_org ON message_events (org_id, occurred_at DESC);

-- ---------- Почтовые серверы, IP и пулы ----------
CREATE TABLE IF NOT EXISTS mta_nodes (
    id           BIGSERIAL PRIMARY KEY,
    name         TEXT NOT NULL UNIQUE,              -- mta1
    api_url      TEXT NOT NULL,                     -- https://mta1.pochtar.org:8443 (HTTP-приём KumoMTA)
    enabled      BOOLEAN NOT NULL DEFAULT TRUE,
    version      TEXT NOT NULL DEFAULT '',
    last_seen_at TIMESTAMPTZ,                       -- последний запрос настроек от узла
    created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS ip_pools (
    id          BIGSERIAL PRIMARY KEY,
    name        TEXT NOT NULL UNIQUE,               -- уровень × поток: transactional, bulk, start-*, spare-*
    description TEXT NOT NULL DEFAULT '',
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
INSERT INTO ip_pools (name, description) VALUES
    ('transactional', 'Основной · транзакционный: проверенные клиенты, входы, коды, уведомления'),
    ('bulk', 'Основной · массовый: рассылки проверенных клиентов'),
    ('start-transactional', 'Стартовый · транзакционный: новые и сомнительные клиенты'),
    ('start-bulk', 'Стартовый · массовый: рассылки новых и сомнительных клиентов'),
    ('spare-transactional', 'Запасной · транзакционный: сюда уходят письма, если основной не принимают'),
    ('spare-bulk', 'Запасной · массовый: сюда уходят рассылки, если основной не принимают')
ON CONFLICT (name) DO NOTHING;

CREATE TABLE IF NOT EXISTS ip_addresses (
    id                BIGSERIAL PRIMARY KEY,
    node_id           BIGINT REFERENCES mta_nodes (id) ON DELETE SET NULL,
    ip                TEXT NOT NULL UNIQUE,
    ptr_name          TEXT NOT NULL DEFAULT '',     -- mta1.pochtar.org — должно совпадать с PTR и EHLO
    pool_id           BIGINT REFERENCES ip_pools (id) ON DELETE SET NULL,
    weight            INT NOT NULL DEFAULT 100,     -- доля в пуле (страница «Выходы» — этап 4)
    status            TEXT NOT NULL DEFAULT 'warmup', -- warmup | active | paused | retired
    warmup_started_at DATE,
    ptr_ok            BOOLEAN,                      -- FCrDNS: IP → PTR → тот же IP
    ptr_checked_at    TIMESTAMPTZ,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- =====================================================================
-- Этап 2. События и защита адресов
-- =====================================================================

-- Подавленные адреса: на них не отправляем. scope: all — никакие письма, bulk — только массовые.
-- Хранятся бессрочно.
CREATE TABLE IF NOT EXISTS suppressions (
    id          BIGSERIAL PRIMARY KEY,
    org_id      BIGINT NOT NULL REFERENCES organizations (id) ON DELETE CASCADE,
    email       TEXT NOT NULL,
    scope       TEXT NOT NULL DEFAULT 'all',        -- all | bulk
    reason      TEXT NOT NULL DEFAULT 'manual',     -- hard_bounce | complaint | unsubscribe | manual | import
    details     TEXT NOT NULL DEFAULT '',
    message_id  BIGINT,                             -- письмо, из-за которого подавили
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_suppressions ON suppressions (org_id, lower(email), scope);
CREATE INDEX IF NOT EXISTS idx_suppressions_org_created ON suppressions (org_id, created_at DESC);

-- Вебхуки клиентов: события пачками до 100, подпись HMAC-SHA256
CREATE TABLE IF NOT EXISTS webhooks (
    id             BIGSERIAL PRIMARY KEY,
    org_id         BIGINT NOT NULL REFERENCES organizations (id) ON DELETE CASCADE,
    url            TEXT NOT NULL,
    secret_enc     TEXT NOT NULL,                   -- Fernet
    events         TEXT[] NOT NULL DEFAULT '{delivered,bounced,failed,complained,unsubscribed}',
    enabled        BOOLEAN NOT NULL DEFAULT TRUE,
    disabled_reason TEXT NOT NULL DEFAULT '',
    last_success_at TIMESTAMPTZ,
    last_error     TEXT NOT NULL DEFAULT '',
    created_at     TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_webhooks_org ON webhooks (org_id);

-- Очередь событий на доставку: одна строка = событие × вебхук
CREATE TABLE IF NOT EXISTS webhook_outbox (
    id           BIGSERIAL PRIMARY KEY,
    webhook_id   BIGINT NOT NULL REFERENCES webhooks (id) ON DELETE CASCADE,
    event        JSONB NOT NULL,
    status       TEXT NOT NULL DEFAULT 'pending',   -- pending | delivered | failed
    attempts     INT NOT NULL DEFAULT 0,
    next_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    last_error   TEXT NOT NULL DEFAULT '',
    created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    delivered_at TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_webhook_outbox_due ON webhook_outbox (webhook_id, next_at) WHERE status = 'pending';
CREATE INDEX IF NOT EXISTS idx_webhook_outbox_created ON webhook_outbox (created_at);

-- Сводка по часам: графики и тревоги не сканируют messages
CREATE TABLE IF NOT EXISTS stats_hourly (
    hour         TIMESTAMPTZ NOT NULL,
    org_id       BIGINT NOT NULL,
    stream       TEXT NOT NULL DEFAULT 'transactional',
    accepted     INT NOT NULL DEFAULT 0,
    delivered    INT NOT NULL DEFAULT 0,
    deferred     INT NOT NULL DEFAULT 0,
    bounced      INT NOT NULL DEFAULT 0,
    failed       INT NOT NULL DEFAULT 0,
    complained   INT NOT NULL DEFAULT 0,
    unsubscribed INT NOT NULL DEFAULT 0,
    suppressed   INT NOT NULL DEFAULT 0,
    PRIMARY KEY (hour, org_id, stream)
);
CREATE INDEX IF NOT EXISTS idx_stats_hourly_org ON stats_hourly (org_id, hour);

CREATE INDEX IF NOT EXISTS idx_messages_created ON messages (created_at);
CREATE INDEX IF NOT EXISTS idx_message_events_type ON message_events (type, occurred_at);

-- ---------- Этап 3: кабинет клиента ----------
-- 2FA — код на почту (решение 9 в docs/plan.md). totp_* остаются под TOTP в будущем
ALTER TABLE users ADD COLUMN IF NOT EXISTS two_factor_at TIMESTAMPTZ;
ALTER TABLE users ADD COLUMN IF NOT EXISTS recovery_codes TEXT[] NOT NULL DEFAULT '{}';   -- sha256 одноразовых кодов

-- Одноразовые коды на почту: подтверждение, вход, сброс пароля, включение 2FA, вход в админку (user_id NULL)
CREATE TABLE IF NOT EXISTS auth_codes (
    id         BIGSERIAL PRIMARY KEY,
    user_id    BIGINT REFERENCES users (id) ON DELETE CASCADE,
    purpose    TEXT NOT NULL,                  -- verify | login | reset | enable_2fa | admin_login
    code_hash  TEXT NOT NULL,
    attempts   INT NOT NULL DEFAULT 0,
    expires_at TIMESTAMPTZ NOT NULL,
    used_at    TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_auth_codes_user ON auth_codes (user_id, purpose, created_at DESC);

-- Приглашения в организацию: ссылка на почту, принимает вошедший пользователь с той же почтой
CREATE TABLE IF NOT EXISTS org_invites (
    id          BIGSERIAL PRIMARY KEY,
    org_id      BIGINT NOT NULL REFERENCES organizations (id) ON DELETE CASCADE,
    email       TEXT NOT NULL,
    role        TEXT NOT NULL DEFAULT 'developer',
    token_hash  TEXT NOT NULL UNIQUE,
    invited_by  BIGINT REFERENCES users (id) ON DELETE SET NULL,
    expires_at  TIMESTAMPTZ NOT NULL,
    accepted_at TIMESTAMPTZ,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_org_invites_org ON org_invites (org_id) WHERE accepted_at IS NULL;

-- Системные письма (коды, приглашения) уходят через нашу же организацию и её подтверждённый домен
INSERT INTO app_settings (key, value) VALUES ('system_org_id', ''), ('system_from_email', ''), ('admin_email', '')
ON CONFLICT (key) DO NOTHING;

-- ---------- Этап 4: выходы, маршруты, прогрев ----------
-- Выход = пул KumoMTA: поток (transactional, bulk, clients), отдельный IP (ip-1-2-3-4) или внешний сервис (ext-<имя>)
CREATE TABLE IF NOT EXISTS external_routes (
    id              BIGSERIAL PRIMARY KEY,
    name            TEXT NOT NULL UNIQUE,            -- unisender → выход ext-unisender
    title           TEXT NOT NULL DEFAULT '',
    host            TEXT NOT NULL,
    port            INT NOT NULL DEFAULT 587,        -- STARTTLS
    username        TEXT NOT NULL DEFAULT '',
    password_enc    TEXT NOT NULL DEFAULT '',        -- token_crypto
    daily_limit     INT NOT NULL DEFAULT 0,          -- 0 = без лимита
    priority        INT NOT NULL DEFAULT 100,
    enabled         BOOLEAN NOT NULL DEFAULT FALSE,
    last_check_at   TIMESTAMPTZ,
    last_check_ok   BOOLEAN,
    last_check_text TEXT NOT NULL DEFAULT '',
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Правила: поток × провайдер × клиент → выходы с весами. Подходит самое точное правило.
CREATE TABLE IF NOT EXISTS routing_rules (
    id         BIGSERIAL PRIMARY KEY,
    stream     TEXT NOT NULL DEFAULT '*',             -- transactional | bulk | *
    provider   TEXT NOT NULL DEFAULT '*',             -- google | mailru | yandex | outlook | other | *
    org_id     BIGINT REFERENCES organizations (id) ON DELETE CASCADE,  -- NULL = все клиенты
    exits      JSONB NOT NULL DEFAULT '[]',           -- [{"exit": "ip-1-2-3-4", "weight": 70}, ...]
    enabled    BOOLEAN NOT NULL DEFAULT TRUE,
    note       TEXT NOT NULL DEFAULT '',
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Потолки прогрева, писем в час с одного IP на провайдера. ip_id NULL — для всех IP в статусе «прогрев»
CREATE TABLE IF NOT EXISTS warmup_limits (
    id           BIGSERIAL PRIMARY KEY,
    ip_id        BIGINT REFERENCES ip_addresses (id) ON DELETE CASCADE,
    provider     TEXT NOT NULL,                      -- default | google | mailru | yandex | outlook
    max_per_hour INT NOT NULL,
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_warmup_limits ON warmup_limits (COALESCE(ip_id, 0), provider);
INSERT INTO warmup_limits (ip_id, provider, max_per_hour) VALUES
    (NULL, 'default', 200), (NULL, 'google', 60), (NULL, 'mailru', 100), (NULL, 'yandex', 100), (NULL, 'outlook', 30)
ON CONFLICT DO NOTHING;

CREATE INDEX IF NOT EXISTS idx_message_events_egress ON message_events (occurred_at, egress) WHERE egress <> '';

-- Пороги автопаузы (используются автоматикой этапов 5 и 7)
INSERT INTO app_settings (key, value) VALUES
    ('autopause_ip_bounce_pct', '10'), ('autopause_ip_min_sent', '50'),
    ('autopause_org_bounce_pct', '5'), ('autopause_org_complaint_pct', '0.3'), ('autopause_org_min_sent', '200')
ON CONFLICT (key) DO NOTHING;

-- ========== Этап 5: умная отправка ==========

-- Провайдер домена получателя по MX (корпоративная почта на Google Workspace, Яндекс 360, VK WorkSpace, M365)
CREATE TABLE IF NOT EXISTS mx_cache (
    domain     TEXT PRIMARY KEY,
    provider   TEXT NOT NULL DEFAULT 'other',          -- google | mailru | yandex | outlook | other
    mx         TEXT NOT NULL DEFAULT '',               -- главный MX
    checked_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_mx_cache_provider ON mx_cache (provider) WHERE provider <> 'other';

-- Блоки и тормоза выходов у провайдеров: ставит автоматика (по ответам серверов) или админ.
-- block — выход не используется для провайдера; throttle — потолок писем в час.
CREATE TABLE IF NOT EXISTS exit_blocks (
    id           BIGSERIAL PRIMARY KEY,
    exit         TEXT NOT NULL,                       -- ip-1-2-3-4 | ext-<имя>
    provider     TEXT NOT NULL DEFAULT '*',           -- google | mailru | yandex | outlook | other | *
    kind         TEXT NOT NULL DEFAULT 'block',       -- block | throttle
    max_per_hour INT,                                 -- для throttle
    reason       TEXT NOT NULL DEFAULT '',
    response     TEXT NOT NULL DEFAULT '',            -- пример ответа сервера
    auto         BOOLEAN NOT NULL DEFAULT TRUE,
    until        TIMESTAMPTZ NOT NULL,
    lifted_at    TIMESTAMPTZ,                         -- снят вручную раньше срока
    created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_exit_blocks_active ON exit_blocks (until) WHERE lifted_at IS NULL;

INSERT INTO app_settings (key, value) VALUES
    ('smart_enabled', '1'),             -- автоматика блоков/тормозов
    ('smart_block_hours', '6'),         -- на сколько снимаем выход у провайдера при блоке
    ('smart_block_min', '3'),           -- минимум ответов «блок» за 15 минут
    ('smart_throttle_min', '10'),       -- минимум ответов «слишком быстро» (421/4.7.x) за 15 минут
    ('failover_attempts', '3'),         -- после стольких временных отказов письмо уходит через запасной выход
    ('warmup_auto', '1'),               -- автоматический прогрев раз в сутки
    ('warmup_growth_pct', '30'),        -- рост потолков при хороших показателях
    ('warmup_target_per_hour', '1000')  -- все потолки IP выше — IP прогрет, статус «в работе»
ON CONFLICT (key) DO NOTHING;

-- ========== Этап 6: репутация ==========
CREATE TABLE IF NOT EXISTS dnsbl_status (
    target       TEXT NOT NULL,                     -- IP или домен
    kind         TEXT NOT NULL DEFAULT 'ip',        -- ip | domain
    list         TEXT NOT NULL,                     -- zen.spamhaus.org …
    listed       BOOLEAN NOT NULL DEFAULT FALSE,
    response     TEXT NOT NULL DEFAULT '',          -- 127.0.0.2 / текст причины / ошибка запроса
    listed_since TIMESTAMPTZ,
    checked_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (target, list)
);
CREATE TABLE IF NOT EXISTS seed_mailboxes (
    id              BIGSERIAL PRIMARY KEY,
    provider        TEXT NOT NULL,                  -- google | mailru | yandex | outlook | other
    email           TEXT NOT NULL UNIQUE,
    imap_host       TEXT NOT NULL,
    imap_port       INT NOT NULL DEFAULT 993,
    username        TEXT NOT NULL DEFAULT '',
    password_enc    TEXT NOT NULL DEFAULT '',       -- пароль приложения, Fernet
    enabled         BOOLEAN NOT NULL DEFAULT TRUE,
    last_check_at   TIMESTAMPTZ,
    last_check_ok   BOOLEAN,
    last_check_text TEXT NOT NULL DEFAULT '',
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE TABLE IF NOT EXISTS placement_tests (
    id          BIGSERIAL PRIMARY KEY,
    token       TEXT NOT NULL UNIQUE,               -- метка в теме письма
    exit        TEXT NOT NULL,
    mailbox_id  BIGINT REFERENCES seed_mailboxes (id) ON DELETE CASCADE,
    message_id  TEXT NOT NULL DEFAULT '',           -- msg_… в журнале писем
    result      TEXT NOT NULL DEFAULT 'pending',    -- pending | inbox | spam | missing | error
    folder      TEXT NOT NULL DEFAULT '',
    sent_at     TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    checked_at  TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_placement_pending ON placement_tests (sent_at) WHERE result = 'pending';
CREATE INDEX IF NOT EXISTS idx_placement_exit ON placement_tests (exit, sent_at DESC);
CREATE TABLE IF NOT EXISTS postmaster_stats (
    provider   TEXT NOT NULL,                       -- google
    domain     TEXT NOT NULL,
    day        DATE NOT NULL,
    data       JSONB NOT NULL DEFAULT '{}'::jsonb,
    fetched_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (provider, domain, day)
);
INSERT INTO app_settings (key, value) VALUES ('dnsbl_enabled','1'),('placement_interval_hours','12'),
    ('gpt_client_id',''),('gpt_client_secret',''),('gpt_refresh_token','') ON CONFLICT (key) DO NOTHING;

-- ========== Этап 7: защита общей репутации, сторонние клиенты, тарифы ==========

-- Тарифы: цена за 1000 писем и суточный лимит по умолчанию. Задаются в админке.
CREATE TABLE IF NOT EXISTS tariffs (
    id                BIGSERIAL PRIMARY KEY,
    name              TEXT NOT NULL,
    price_per_1000    NUMERIC(12, 2) NOT NULL DEFAULT 0,  -- рублей за 1000 писем
    daily_limit       INT NOT NULL DEFAULT 0,             -- 0 — не трогать лимит клиента
    description       TEXT NOT NULL DEFAULT '',
    active            BOOLEAN NOT NULL DEFAULT TRUE,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

ALTER TABLE organizations ADD COLUMN IF NOT EXISTS is_client BOOLEAN NOT NULL DEFAULT FALSE;  -- устарело: вместо него trust / trust_mode
ALTER TABLE organizations ADD COLUMN IF NOT EXISTS tariff_id BIGINT REFERENCES tariffs (id) ON DELETE SET NULL;
ALTER TABLE organizations ADD COLUMN IF NOT EXISTS balance NUMERIC(14, 4) NOT NULL DEFAULT 0;  -- рубли
ALTER TABLE organizations ADD COLUMN IF NOT EXISTS note TEXT NOT NULL DEFAULT '';
ALTER TABLE organizations ADD COLUMN IF NOT EXISTS score INT;                                  -- 0..100, NULL — мало данных
ALTER TABLE organizations ADD COLUMN IF NOT EXISTS score_details JSONB NOT NULL DEFAULT '{}'::jsonb;
ALTER TABLE organizations ADD COLUMN IF NOT EXISTS score_at TIMESTAMPTZ;
ALTER TABLE organizations ADD COLUMN IF NOT EXISTS limit_grown_at TIMESTAMPTZ;

-- Уровень доверия: start — стартовый пул (новые и сомнительные), trusted — общие пулы потоков.
-- trust_mode: auto — по рейтингу (clients.update_trust), start / trusted — закреплено админом.
ALTER TABLE organizations ADD COLUMN IF NOT EXISTS trust TEXT;
ALTER TABLE organizations ADD COLUMN IF NOT EXISTS trust_mode TEXT NOT NULL DEFAULT 'auto';
ALTER TABLE organizations ADD COLUMN IF NOT EXISTS trust_at TIMESTAMPTZ;
UPDATE organizations SET trust = CASE WHEN is_client THEN 'start' ELSE 'trusted' END,
                         trust_mode = CASE WHEN is_client THEN 'auto' ELSE 'trusted' END
 WHERE trust IS NULL;   -- один раз: свои бренды — закреплены доверенными, сторонние — со стартового
ALTER TABLE organizations ALTER COLUMN trust SET DEFAULT 'start';
ALTER TABLE organizations ALTER COLUMN trust SET NOT NULL;
DELETE FROM app_settings WHERE key = 'clients_pool_enabled';   -- стартовый пул теперь по уровню доверия

-- Движение денег: пополнение, списание за письма (одна строка на клиента в сутки), ручная правка
CREATE TABLE IF NOT EXISTS org_ledger (
    id         BIGSERIAL PRIMARY KEY,
    org_id     BIGINT NOT NULL REFERENCES organizations (id) ON DELETE CASCADE,
    kind       TEXT NOT NULL,                       -- topup | charge | manual
    amount     NUMERIC(14, 4) NOT NULL,             -- + пополнение, − списание
    messages   INT NOT NULL DEFAULT 0,              -- для charge: сколько писем
    ref        TEXT NOT NULL DEFAULT '',            -- id платежа / charge:<дата>
    note       TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_org_ledger_ref ON org_ledger (org_id, kind, ref) WHERE ref <> '';
CREATE INDEX IF NOT EXISTS idx_org_ledger_org ON org_ledger (org_id, id DESC);

-- Платежи ЮKassa
CREATE TABLE IF NOT EXISTS payments (
    id          BIGSERIAL PRIMARY KEY,
    org_id      BIGINT NOT NULL REFERENCES organizations (id) ON DELETE CASCADE,
    user_id     BIGINT,
    amount      NUMERIC(12, 2) NOT NULL,
    status      TEXT NOT NULL DEFAULT 'new',        -- new | pending | succeeded | canceled | error
    provider_id TEXT NOT NULL DEFAULT '',
    url         TEXT NOT NULL DEFAULT '',
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    paid_at     TIMESTAMPTZ
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_payments_provider ON payments (provider_id) WHERE provider_id <> '';
CREATE INDEX IF NOT EXISTS idx_payments_org ON payments (org_id, id DESC);

-- Проверки рассылок перед отправкой (preflight): результат по содержимому письма
CREATE TABLE IF NOT EXISTS preflight_checks (
    hash       TEXT PRIMARY KEY,                    -- sha256 организации, темы и тела
    org_id     BIGINT NOT NULL REFERENCES organizations (id) ON DELETE CASCADE,
    subject    TEXT NOT NULL DEFAULT '',
    ok         BOOLEAN NOT NULL,
    score      INT NOT NULL DEFAULT 100,
    problems   JSONB NOT NULL DEFAULT '[]'::jsonb,  -- [{code, text, fatal, penalty}]
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_preflight_org ON preflight_checks (org_id, created_at DESC);

INSERT INTO app_settings (key, value) VALUES
    ('preflight_enabled', '1'), ('preflight_min_score', '50'), ('preflight_max_kb', '500'),
    ('rspamd_url', ''), ('rspamd_reject_score', '10'),
    ('review_daily_limit', '100'), ('client_start_limit', '1000'),
    ('client_limit_growth_pct', '50'), ('client_limit_max', '200000'), ('client_good_score', '90'),
    ('default_tariff_id', ''),
    ('trust_min_days', '14'), ('trust_min_delivered', '2000'), ('trust_min_score', '90'),
    ('trust_drop_score', '70'), ('trust_drop_min_sent', '100'),
    ('yookassa_shop_id', ''), ('yookassa_secret_key', ''), ('yookassa_vat_code', '1'), ('topup_min_rub', '100')
ON CONFLICT (key) DO NOTHING;

-- ---------- Этап 8: шаблоны, отложенная отправка, открытия и клики ----------
ALTER TABLE messages ADD COLUMN IF NOT EXISTS send_at TIMESTAMPTZ;            -- отложенное письмо (status scheduled)
ALTER TABLE messages ADD COLUMN IF NOT EXISTS template_id BIGINT;
ALTER TABLE messages ADD COLUMN IF NOT EXISTS template_version INT;
ALTER TABLE messages ADD COLUMN IF NOT EXISTS opened_at TIMESTAMPTZ;
ALTER TABLE messages ADD COLUMN IF NOT EXISTS clicked_at TIMESTAMPTZ;
CREATE INDEX IF NOT EXISTS idx_messages_scheduled ON messages (send_at) WHERE status = 'scheduled';
CREATE INDEX IF NOT EXISTS idx_messages_template ON messages (template_id, created_at) WHERE template_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_events_engaged ON message_events (org_id, occurred_at) WHERE type IN ('opened', 'clicked');
ALTER TABLE stats_hourly ADD COLUMN IF NOT EXISTS opened INT NOT NULL DEFAULT 0;
ALTER TABLE stats_hourly ADD COLUMN IF NOT EXISTS clicked INT NOT NULL DEFAULT 0;

CREATE TABLE IF NOT EXISTS templates (
    id          BIGSERIAL PRIMARY KEY,
    org_id      BIGINT NOT NULL REFERENCES organizations (id) ON DELETE CASCADE,
    slug        TEXT NOT NULL,                      -- имя для API: "template": "welcome"
    name        TEXT NOT NULL,
    version     INT NOT NULL DEFAULT 0,             -- текущая версия
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_templates_slug ON templates (org_id, lower(slug));

CREATE TABLE IF NOT EXISTS template_versions (
    id          BIGSERIAL PRIMARY KEY,
    template_id BIGINT NOT NULL REFERENCES templates (id) ON DELETE CASCADE,
    version     INT NOT NULL,
    subject     TEXT NOT NULL DEFAULT '',
    html        TEXT NOT NULL DEFAULT '',
    text        TEXT NOT NULL DEFAULT '',
    sample      JSONB NOT NULL DEFAULT '{}'::jsonb, -- пример значений переменных для предпросмотра
    note        TEXT NOT NULL DEFAULT '',
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (template_id, version)
);

-- ---------- Установка новых почтовых узлов по SSH (страница «Серверы и потоки») ----------
CREATE TABLE IF NOT EXISTS server_installs (
    id          BIGSERIAL PRIMARY KEY,
    ip          TEXT NOT NULL,
    ssh_port    INT NOT NULL DEFAULT 22,
    node_name   TEXT NOT NULL,
    hostname    TEXT NOT NULL,
    pool        TEXT NOT NULL DEFAULT 'bulk',
    title       TEXT NOT NULL DEFAULT '',
    status      TEXT NOT NULL DEFAULT 'queued',     -- queued | running | done | failed
    step        TEXT NOT NULL DEFAULT '',
    log         TEXT NOT NULL DEFAULT '',
    error       TEXT NOT NULL DEFAULT '',
    host_key    TEXT NOT NULL DEFAULT '',            -- ключ сервера с первого входа (защита от подмены)
    node_id     BIGINT REFERENCES mta_nodes (id) ON DELETE SET NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    finished_at TIMESTAMPTZ
);

-- ---------- Личные серверы клиентов ----------
-- Сервер с org_id — личный: его IP не входят в общие пулы, письма клиента уходят только с них (выход own-<org_id>).
ALTER TABLE mta_nodes ADD COLUMN IF NOT EXISTS org_id BIGINT REFERENCES organizations (id) ON DELETE SET NULL;
-- личный сервер недоступен: wait — письма ждут в очереди; shared — уходят по общей схеме
ALTER TABLE organizations ADD COLUMN IF NOT EXISTS own_fallback TEXT NOT NULL DEFAULT 'wait';

-- ---------- Пулы: уровень (основной / стартовый / запасной) × поток (транзакционный / массовый) ----------
-- Было: clients (стартовый) и spare (запасной) общие на оба потока — их IP уходят в транзакционные половины.
UPDATE ip_pools SET description = 'Основной · транзакционный: проверенные клиенты, входы, коды, уведомления'
 WHERE name = 'transactional';
UPDATE ip_pools SET description = 'Основной · массовый: рассылки проверенных клиентов' WHERE name = 'bulk';
UPDATE ip_addresses SET pool_id = (SELECT id FROM ip_pools WHERE name = 'start-transactional')
 WHERE pool_id = (SELECT id FROM ip_pools WHERE name = 'clients');
UPDATE ip_addresses SET pool_id = (SELECT id FROM ip_pools WHERE name = 'spare-transactional')
 WHERE pool_id = (SELECT id FROM ip_pools WHERE name = 'spare');
UPDATE server_installs SET pool = 'start-transactional' WHERE pool = 'clients';
UPDATE server_installs SET pool = 'spare-transactional' WHERE pool = 'spare';
UPDATE routing_rules r SET exits = (
    SELECT COALESCE(jsonb_agg(CASE e->>'exit'
               WHEN 'clients' THEN jsonb_set(e, '{exit}', '"start-transactional"')
               WHEN 'spare' THEN jsonb_set(e, '{exit}', '"spare-transactional"')
               ELSE e END), '[]'::jsonb)
      FROM jsonb_array_elements(r.exits) e)
 WHERE EXISTS (SELECT 1 FROM jsonb_array_elements(r.exits) e WHERE e->>'exit' IN ('clients', 'spare'));
DELETE FROM ip_pools WHERE name IN ('clients', 'spare');
-- запасной выход теперь свой у каждого потока
INSERT INTO app_settings (key, value)
SELECT 'failover_transactional', CASE value WHEN 'spare' THEN 'spare-transactional'
                                            WHEN 'clients' THEN 'start-transactional' ELSE value END
  FROM app_settings WHERE key = 'failover_exit'
ON CONFLICT (key) DO NOTHING;
INSERT INTO app_settings (key, value)
SELECT 'failover_bulk', CASE value WHEN 'spare' THEN 'spare-bulk' WHEN 'clients' THEN 'start-bulk' ELSE value END
  FROM app_settings WHERE key = 'failover_exit'
ON CONFLICT (key) DO NOTHING;
DELETE FROM app_settings WHERE key = 'failover_exit';
INSERT INTO app_settings (key, value) VALUES
    ('failover_transactional', 'spare-transactional'), ('failover_bulk', 'spare-bulk'),
    ('new_client_trust', 'start'),   -- куда попадают новые клиенты: start | trusted
    ('trust_auto', '1')              -- переводить клиентов между уровнями по рейтингу
ON CONFLICT (key) DO NOTHING;
-- trust_mode: auto — уровень меняет рейтинг, manual — уровень закреплён админом
UPDATE organizations SET trust_mode = 'manual' WHERE trust_mode IN ('start', 'trusted');

-- Правило для уровня доверия: * — все клиенты, start — только стартовые (потоки «Стартовые · …» на схеме)
ALTER TABLE routing_rules ADD COLUMN IF NOT EXISTS trust TEXT NOT NULL DEFAULT '*';
