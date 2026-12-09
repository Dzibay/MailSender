--[[
Почтарь — политика узла KumoMTA.

Что делает:
  • SMTP-приём 587 (STARTTLS) и, если включено, 465 (SSL) — только с логином (AUTH PLAIN).
    Логин/пароль проверяет наш backend: POST /api/mta/auth (ответ кэшируется на 1 минуту).
  • HTTP-приём (inject) на 8000 — только для нашего backend, Basic-auth pochtar:<MTA_SECRET>.
  • Для каждого письма: домен From должен быть проверенным доменом клиента →
    envelope-from = bounce@bounce.<домен> → DKIM-подпись ключом клиента → поток = tenant.
  • Выход письма (пул потока, отдельный IP или внешний сервис) — по правилам маршрутизации из админки:
    поток × провайдер получателя × клиент → выходы с весами. Пулы, IP, правила и потолки прогрева
    берутся из backend (GET /api/mta/config, раз в минуту) — правки в админке применяются без перезапуска.
  • Все события (принято, доставлено, отложено, отказ) пачками уходят в backend: POST /api/mta/events.
  • Тестовый режим (MTA_TEST_SMARTHOST=mailpit:1025): всё уходит в Mailpit, IP не привязываются.

Переменные окружения — см. mta/.env.example.
]]
local kumo = require 'kumo'
local log_hooks = require 'policy-extras.log_hooks'
local shaping = require 'policy-extras.shaping'

local function env(name, default)
  local v = os.getenv(name)
  if v == nil or v == '' then
    return default
  end
  return v
end

local BACKEND = env('POCHTAR_BACKEND_URL', 'http://host.docker.internal:8000/api')
local SECRET = env('MTA_SECRET', '')
local NODE = env('MTA_NODE_NAME', 'mta1')
local HOSTNAME = env('MTA_HOSTNAME', 'mta1.pochtar.org')
local SMARTHOST = env('MTA_TEST_SMARTHOST', nil)       -- задан = тестовый режим
local function readable(path)
  if not path or path == '' then
    return false
  end
  local f = io.open(path, 'r')
  if not f then
    return false
  end
  f:close()
  return true
end

local TLS_CERT = env('MTA_TLS_CERT', nil)              -- пусто или файла ещё нет = самоподписанный
local TLS_KEY = env('MTA_TLS_KEY', nil)
if not (readable(TLS_CERT) and readable(TLS_KEY)) then
  TLS_CERT, TLS_KEY = nil, nil
end
local IMPLICIT_TLS = env('MTA_IMPLICIT_TLS', '0') == '1' -- порт 465: нужен образ kumomta:main (dev)
local INGRESS = env('MTA_INGRESS', '0') == '1'          -- приём на основном сервере: письмо не шлём, отдаём backend
local VERSION = env('MTA_VERSION_LABEL', '')

if SECRET == '' then
  error('MTA_SECRET не задан')
end

-- Служебные заголовки, которые клиент не может подставить сам
local INTERNAL_HEADERS = { 'X-Pochtar-Id', 'X-Pochtar-Org', 'X-Pochtar-Stream', 'X-Pochtar-Exit' }
local DKIM_HEADERS = {
  'From', 'To', 'Cc', 'Subject', 'Date', 'Message-ID', 'Reply-To',
  'MIME-Version', 'Content-Type', 'List-Unsubscribe', 'List-Unsubscribe-Post', 'Feedback-ID',
}

-- ---------- Запросы в backend ----------

local function backend_call(method, path, body)
  local client = kumo.http.build_client { timeout = '10 seconds' }
  local url = BACKEND .. path
  local response
  if method == 'POST' then
    response = client
      :post(url)
      :bearer_auth(SECRET)
      :header('Content-Type', 'application/json')
      :body(kumo.serde.json_encode(body or {}))
      :send()
  else
    response = client:get(url):bearer_auth(SECRET):send()
  end
  if not response:status_is_success() then
    error(string.format('backend %s %s: %d', method, path, response:status_code()))
  end
  return kumo.serde.json_parse(response:text())
end

-- Ошибки не кэшируются: memoize сохраняет только успешный результат
local smtp_auth = kumo.memoize(function(username, password)
  return backend_call('POST', '/mta/auth', { username = username, password = password, node = NODE })
end, { name = 'pochtar_smtp_auth', ttl = '1 minute', capacity = 10000 })

local dkim_info = kumo.memoize(function(domain)
  return backend_call('GET', '/mta/dkim?domain=' .. domain)
end, { name = 'pochtar_dkim', ttl = '5 minutes', capacity = 10000 })

local node_config_cached = kumo.memoize(function()
  return backend_call('GET', '/mta/config?node=' .. NODE .. '&version=' .. VERSION)
end, { name = 'pochtar_node_config', ttl = '1 minute', capacity = 1 })

local last_config = nil
local function node_config()
  -- backend недоступен — работаем на последних известных настройках
  local ok, cfg = pcall(node_config_cached)
  if ok then
    last_config = cfg
    return cfg
  end
  if last_config then
    kumo.log_warn('backend недоступен, настройки IP из кэша: ' .. tostring(cfg))
    return last_config
  end
  error(cfg)
end

-- ---------- Инициализация ----------

kumo.on('init', function()
  kumo.define_spool { name = 'data', path = '/var/spool/kumomta/data' }
  kumo.define_spool { name = 'meta', path = '/var/spool/kumomta/meta' }

  kumo.configure_local_logs {
    log_dir = '/var/log/kumomta',
    max_segment_duration = '1 minute',
    headers = { 'X-Pochtar-Id', 'Subject' },
    meta = { 'pch_org', 'pch_stream', 'pch_source' },
  }

  local listener = {
    hostname = HOSTNAME,
    relay_hosts = { '127.0.0.1' },   -- снаружи отправка только с логином (см. get_listener_domain)
    max_message_size = 25 * 1024 * 1024,
    max_recipients_per_message = 50,
    tls_certificate = TLS_CERT,
    tls_private_key = TLS_KEY,
  }

  listener.listen = '0.0.0.0:587'
  kumo.start_esmtp_listener(listener)

  -- порт 25: только входящие отказы (DSN) и жалобы (ARF) на bounce.<домен> клиента, см. get_listener_domain.
  -- Приёмник на основном сервере почту наружу не отправляет, отказы принимает узел отправки.
  if not INGRESS then
    listener.listen = '0.0.0.0:25'
    kumo.start_esmtp_listener(listener)
  end

  if IMPLICIT_TLS then
    listener.listen = '0.0.0.0:465'
    listener.tls_mode = 'ImplicitTls'
    kumo.start_esmtp_listener(listener)
  end

  kumo.start_http_listener {
    listen = '0.0.0.0:8000',
    -- без логина — только health/metrics с localhost; inject требует Basic-auth
    trusted_hosts = { '127.0.0.1', '::1' },
  }
end)

-- ---------- События → backend ----------
-- Регистрируется ДО get_queue_config ниже: обработчик log_hooks должен первым забрать свою очередь,
-- иначе записи журнала уйдут как обычные письма.

log_hooks:new {
  name = 'pochtar',
  batch_size = 100,
  log_parameters = {
    headers = { 'X-Pochtar-Id', 'From', 'Subject' },
    meta = { 'pch_id', 'pch_org', 'pch_stream', 'pch_cred', 'pch_source', 'pch_tags', 'pch_metadata', 'pch_relay' },
  },
  queue_config = { retry_interval = '30 seconds', max_retry_interval = '10 minutes', max_age = '3 days' },
  constructor = function(domain, tenant, campaign)
    local connection = {}
    local client = kumo.http.build_client { timeout = '30 seconds' }

    function connection:send_batch(messages)
      local payload = {}
      for _, msg in ipairs(messages) do
        table.insert(payload, msg:get_meta 'log_record')
      end
      local response = client
        :post(BACKEND .. '/mta/events')
        :bearer_auth(SECRET)
        :header('Content-Type', 'application/json')
        :body(kumo.serde.json_encode(payload))
        :send()
      local disposition = string.format('%d %s', response:status_code(), response:status_reason())
      if response:status_is_success() then
        return disposition
      end
      kumo.reject(400, disposition)   -- 4xx = повторить позже
    end

    function connection:close()
      client:close()
    end

    return connection
  end,
}

-- ---------- Письма клиентов с личным сервером ----------
-- Такое письмо, принятое по SMTP на общем узле, не отправляется отсюда: очередь pch-relay передаёт его
-- в backend, а тот — на личный сервер клиента. Backend недоступен — письмо ждёт в очереди и уходит позже.

local RELAY_QUEUE = 'pch-relay'

kumo.on('pch_relay_connection', function(domain, tenant, campaign)
  local connection = {}
  local client = kumo.http.build_client { timeout = '60 seconds' }

  function connection:send(msg)
    local rcpt = msg:recipient()
    local response = client
      :post(BACKEND .. '/mta/relay')
      :bearer_auth(SECRET)
      :header('Content-Type', 'application/json')
      :body(kumo.serde.json_encode {
        id = msg:get_meta 'pch_id',
        org = tonumber(msg:get_meta 'pch_org'),
        stream = msg:get_meta 'pch_stream' or 'transactional',
        cred = msg:get_meta 'pch_cred',
        pch_tags = msg:get_meta 'pch_tags',
        pch_metadata = msg:get_meta 'pch_metadata',
        recipient = rcpt.user .. '@' .. rcpt.domain,
        content = msg:get_data(),
      })
      :send()
    local disposition = string.format('%d %s', response:status_code(), response:status_reason())
    if response:status_is_success() then
      return disposition
    end
    kumo.reject(400, disposition)   -- 4xx = повторить позже
  end

  function connection:close()
    client:close()
  end

  return connection
end)

-- HTTP inject: доступ только у backend
kumo.on('http_server_validate_auth_basic', function(user, password)
  return user == 'pochtar' and password == SECRET
end)

-- ---------- SMTP: логин и право на отправку ----------

kumo.on('smtp_server_auth_plain', function(authz, authc, password, conn_meta)
  if authc == '' or password == '' then
    return false
  end
  local ok, res = pcall(smtp_auth, authc, password)
  if not ok then
    kumo.log_error('auth: backend недоступен: ' .. tostring(res))
    kumo.reject(454, '4.7.0 Temporary authentication failure')
  end
  if not res.ok then
    return false
  end
  conn_meta:set_meta('pch_org', tostring(res.org_id))
  conn_meta:set_meta('pch_stream', res.stream)
  conn_meta:set_meta('pch_cred', tostring(res.credential_id))
  conn_meta:set_meta('pch_domains', table.concat(res.domains or {}, ','))
  return true
end)

local function is_bounce_domain(domain)
  return string.find(string.lower(domain or ''), '^bounce%.') ~= nil
end

-- Ретрансляция на любые домены — только после успешного AUTH.
-- На bounce.<домен> принимаем от кого угодно, но только отчёты: отказы (OOB) и жалобы (ARF) —
-- KumoMTA разберёт их, запишет в журнал (→ backend) и никуда не перешлёт; прочее отклонит.
kumo.on('get_listener_domain', function(domain, listener, conn_meta)
  if conn_meta:get_meta 'authz_id' then
    local peer = conn_meta:get_meta 'received_from' or ''
    local ip = string.match(peer, '^%[?(.-)%]?:%d+$') or peer
    return kumo.make_listener_domain { relay_from = { ip } }
  end
  if is_bounce_domain(domain) then
    return kumo.make_listener_domain { log_oob = true, log_arf = true }
  end
end)

-- Адрес в списке подавления клиента — отклоняем сразу при RCPT TO (как и в HTTP API)
local function urlencode(s)
  return (string.gsub(s, '[^%w%-%._~@]', function(c)
    return string.format('%%%02X', string.byte(c))
  end))
end

local suppressed_cached = kumo.memoize(function(org, stream, email)
  return backend_call('GET', string.format('/mta/suppressed?org=%s&stream=%s&email=%s', urlencode(org),
    urlencode(stream), urlencode(string.lower(email)))).suppressed
end, { name = 'pochtar_suppressed', ttl = '1 minute', capacity = 100000 })

kumo.on('smtp_server_rcpt_to', function(recipient, conn_meta)
  local org = conn_meta:get_meta 'pch_org'
  if not org then
    return
  end
  local email = recipient.user .. '@' .. recipient.domain
  local ok, res = pcall(suppressed_cached, org, conn_meta:get_meta 'pch_stream' or 'transactional', email)
  if ok and res then
    kumo.reject(550, '5.7.1 Recipient is on the suppression list (unsubscribed, complained or invalid)')
  end
end)

-- ---------- Выбор выхода ----------

local function pick_weighted(exits)
  local total = 0
  for _, e in ipairs(exits) do
    total = total + e.weight
  end
  if total <= 0 then
    return nil
  end
  local r = math.random() * total
  for _, e in ipairs(exits) do
    r = r - e.weight
    if r <= 0 then
      return e.name
    end
  end
  return exits[#exits].name
end

-- Провайдер получателя: по домену (gmail.com…) или по MX (корпоративная почта на Google/Яндекс/VK) — из backend
local function provider_of(cfg, rcpt_domain)
  return (cfg.domain_providers or {})[string.lower(rcpt_domain or '')] or 'other'
end

-- Умная отправка: выход снят у провайдера (блок по репутации) — backend присылает blocks[выход][провайдер]
local function is_blocked(cfg, exit_name, provider)
  local b = (cfg.blocks or {})[exit_name]
  return b ~= nil and (b[provider] or b['*']) and true or false
end

-- Конфиг из kumo.memoize — это MemoizedTable (userdata): индекс, pairs, ipairs и длина работают,
-- а встроенный next() и проверка type() == 'table' — нет (next ждёт настоящую таблицу).
local function is_map(v)
  if type(v) == 'table' then
    return true
  end
  if type(v) ~= 'userdata' then
    return false
  end
  local ok = pcall(pairs, v)
  return ok
end

local function map_nonempty(v)
  if not is_map(v) then
    return false
  end
  for _ in pairs(v) do
    return true
  end
  return false
end

-- Запасной выход: backend присылает failover_of[выход] (основные пулы и их IP → запасной пул своего потока,
-- стартовые, запасные и личные — без запасного) и failover_streams[поток] для остальных выходов.
-- Старый backend присылал одну строку failover — она остаётся последним вариантом.
local function failover_for(cfg, exit_name, stream)
  local map = cfg.failover_of
  if is_map(map) and exit_name and map[exit_name] ~= nil then
    return map[exit_name]
  end
  local by_stream = cfg.failover_streams
  if is_map(by_stream) and stream and by_stream[stream] ~= nil then
    return by_stream[stream]
  end
  return cfg.failover or ''
end

local function not_blocked(cfg, exits, provider)
  local out = {}
  for _, e in ipairs(exits or {}) do
    if not is_blocked(cfg, e.name, provider) then
      table.insert(out, e)
    end
  end
  return out
end

-- Правила уже отсортированы backend'ом (самые точные первыми) и содержат только рабочие выходы.
-- Ни одно не подошло — письмо идёт в пул своего потока.
local function choose_exit(stream, rcpt_domain, org_id, forced)
  local ok, cfg = pcall(node_config)
  if not ok then
    return stream
  end
  if forced and forced ~= '' and (cfg.pools or {})[forced] then
    return forced
  end
  local provider = provider_of(cfg, rcpt_domain)
  local org = tonumber(org_id) or 0
  for _, r in ipairs(cfg.routes or {}) do
    if (r.stream == '*' or r.stream == stream) and (r.provider == '*' or r.provider == provider)
      and (r.org == 0 or r.org == org) then
      local name = pick_weighted(not_blocked(cfg, r.exits, provider))
      if name then
        return name
      end
    end
  end
  return stream
end

-- ---------- Общая обработка письма ----------

local function prepare(msg, org_id, stream, forced_exit)
  local from = msg:from_header()
  if not from then
    kumo.reject(550, '5.6.0 From header is required')
  end
  local domain = string.lower(from.domain)

  local ok, info = pcall(dkim_info, domain)
  if not ok then
    kumo.log_error('dkim: backend недоступен: ' .. tostring(info))
    kumo.reject(451, '4.3.0 Temporary failure, try again later')
  end
  if not info.ok or tostring(info.org_id) ~= tostring(org_id) then
    kumo.reject(550, '5.7.1 Sender domain ' .. domain .. ' is not verified for this account')
  end

  msg:set_sender('bounce@' .. info.bounce_host)
  msg:set_meta('pch_org', tostring(org_id))
  msg:set_meta('pch_stream', stream)
  local exit = choose_exit(stream, msg:recipient().domain, org_id, forced_exit)
  msg:set_meta('pch_exit', exit)
  msg:set_meta('tenant', exit)        -- tenant → выход (get_queue_config)

  -- для отчётов о жалобах: Gmail Postmaster (Feedback-ID) и Mail.ru Postmaster (X-Postmaster-Msgtype)
  msg:remove_all_named_headers 'Feedback-ID'
  msg:remove_all_named_headers 'X-Postmaster-Msgtype'
  msg:prepend_header('Feedback-ID', string.format('%s:o%s:pochtar', stream, tostring(org_id)))
  msg:prepend_header('X-Postmaster-Msgtype', stream)

  msg:dkim_sign(kumo.dkim.rsa_sha256_signer {
    domain = domain,
    selector = info.selector,
    headers = DKIM_HEADERS,
    key = { key_data = info.key_pem },
  })
end

-- Письмо пришло по SMTP от клиента
kumo.on('smtp_server_message_received', function(msg, conn_meta)
  local org_id = msg:get_meta 'pch_org'
  if not org_id then
    if is_bounce_domain(msg:recipient().domain) then
      return   -- входящий отказ/жалоба: разбор и журнал делает сам KumoMTA (log_oob / log_arf)
    end
    kumo.reject(530, '5.7.0 Authentication required')
  end

  local from = msg:from_header()
  local allowed = ',' .. (msg:get_meta 'pch_domains' or '') .. ','
  if not from or not string.find(allowed, ',' .. string.lower(from.domain) .. ',', 1, true) then
    kumo.reject(550, '5.7.1 Sender domain is not allowed for this account')
  end

  -- теги и метаданные клиента: из заголовков в meta, сами заголовки вырезаем
  local tags = msg:get_first_named_header_value 'X-Pochtar-Tags'
  local metadata = msg:get_first_named_header_value 'X-Pochtar-Metadata'
  if tags then
    msg:set_meta('pch_tags', tags)
  end
  if metadata then
    msg:set_meta('pch_metadata', metadata)
  end
  for _, name in ipairs { 'X-Pochtar-Tags', 'X-Pochtar-Metadata', table.unpack(INTERNAL_HEADERS) } do
    msg:remove_all_named_headers(name)
  end

  -- допуск: статус клиента, суточный лимит, баланс; массовая рассылка — проверка содержимого (preflight).
  -- backend недоступен — не теряем письма, принимаем.
  local okA, adm = pcall(backend_call, 'POST', '/mta/admit',
    { org = tonumber(org_id), stream = msg:get_meta 'pch_stream' or 'transactional', content = msg:get_data() })
  if okA and adm and adm.ok == false then
    kumo.reject(adm.code or 550, adm.text or '5.7.1 Message rejected')
  elseif not okA then
    kumo.log_error('admit: backend недоступен: ' .. tostring(adm))
  end

  local public_id = 'msg_' .. msg:id()
  msg:prepend_header('X-Pochtar-Id', public_id)
  msg:set_meta('pch_id', public_id)
  msg:set_meta('pch_source', 'smtp')

  -- Приёмник (основной сервер) и чужой личный сервер: письмо не отправляем отсюда.
  -- Очередь pch-relay отдаёт его backend, а тот выбирает узел отправки.
  local relay = INGRESS
  if not relay then
    local okC, cfg = pcall(node_config)
    relay = okC and (cfg.own_relay or {})[tostring(org_id)]
  end
  if relay then
    msg:set_meta('pch_relay', '1')
    msg:set_meta('queue', RELAY_QUEUE)
    return
  end
  prepare(msg, org_id, msg:get_meta 'pch_stream')
end)

-- Письмо передано нашим backend через HTTP inject
kumo.on('http_message_generated', function(msg)
  local org_id = msg:get_first_named_header_value 'X-Pochtar-Org'
  local stream = msg:get_first_named_header_value 'X-Pochtar-Stream' or 'transactional'
  if not org_id then
    kumo.reject(550, '5.7.0 Missing X-Pochtar-Org')
  end
  msg:remove_all_named_headers 'X-Pochtar-Org'
  msg:remove_all_named_headers 'X-Pochtar-Stream'
  local forced = msg:get_first_named_header_value 'X-Pochtar-Exit'
  msg:remove_all_named_headers 'X-Pochtar-Exit'
  msg:set_meta('pch_id', msg:get_first_named_header_value 'X-Pochtar-Id' or '')
  msg:set_meta('pch_source', 'api')
  prepare(msg, org_id, stream, forced)
end)

-- ---------- Маршрутизация: выход → пул IP / внешний сервис ----------

local function externals()
  local ok, cfg = pcall(node_config)
  return ok and cfg.externals or {}
end

kumo.on('get_queue_config', function(domain, tenant, campaign, routing_domain)
  if domain == RELAY_QUEUE then
    return kumo.make_queue_config {
      protocol = { custom_lua = { constructor = 'pch_relay_connection' } },
      max_age = '3 days',
      retry_interval = '1 minute',
      max_retry_interval = '20 minutes',
    }
  end
  local pool_name = tenant or 'transactional'
  local ok, cfg = pcall(node_config)
  if not ok then
    cfg = {}
  end
  local exts = cfg.externals or {}
  if string.sub(pool_name, 1, 4) == 'ext-' and not exts[pool_name] then
    pool_name = 'transactional'   -- внешний выход удалён — оставшиеся письма уходят с наших IP
  end
  local provider = provider_of(cfg, domain)
  -- весь выход снят у этого провайдера — сразу запасной
  local spare = failover_for(cfg, pool_name, nil)
  if is_blocked(cfg, pool_name, provider) and spare ~= '' then
    pool_name = spare
  end
  local ext = exts[pool_name]
  local egress_pool = pool_name
  if not ext and map_nonempty(cfg.blocks) then
    -- есть блоки: пул «выход@провайдер» — из него get_egress_pool уберёт снятые IP
    egress_pool = pool_name .. '@' .. provider
  end
  local params = {
    egress_pool = egress_pool,
    max_age = '3 days',
    retry_interval = '5 minutes',
    max_retry_interval = '4 hours',
  }
  if SMARTHOST then
    params.protocol = { smtp = { mx_list = { SMARTHOST } } }
  elseif ext then
    params.protocol = { smtp = { mx_list = { ext.host } } }   -- внешний релей вместо MX получателя
  end
  return kumo.make_queue_config(params)
end)

kumo.on('get_egress_pool', function(name)
  local cfg = node_config()
  local base, provider = string.match(name, '^(.-)@(.+)$')
  base = base or name
  local entries = cfg.pools[base]
  if provider then
    entries = not_blocked(cfg, entries, provider)
    local failover = failover_for(cfg, base, nil)
    if #entries == 0 and failover ~= '' and failover ~= base and string.sub(failover, 1, 4) ~= 'ext-' then
      entries = not_blocked(cfg, cfg.pools[failover], provider)   -- все IP выхода сняты — запасной пул
    end
  end
  if not entries or #entries == 0 then
    -- нет IP в пуле — письма ждут в очереди (лучше задержка, чем отправка с непрогретого IP
    -- или с IP, который провайдер сейчас блокирует)
    error('в пуле ' .. name .. ' нет IP для узла ' .. NODE)
  end
  return kumo.make_egress_pool { name = name, entries = entries }
end)

kumo.on('get_egress_source', function(name)
  local src = node_config().sources[name]
  if not src then
    error('неизвестный выход ' .. name)
  end
  local params = { name = name, ehlo_domain = src.ehlo_domain ~= '' and src.ehlo_domain or HOSTNAME }
  if not SMARTHOST and src.source_address ~= '' then
    params.source_address = src.source_address
  end
  return kumo.make_egress_source(params)
end)

-- Провайдер по имени MX (site_name — список MX через «|» в скобках или одно имя)
local function mx_provider(cfg, site_name)
  local site = string.lower(site_name or '')
  for _, m in ipairs(cfg.mx_providers or {}) do
    if string.find(site, m.suffix, 1, true) then
      return m.provider
    end
  end
  return 'default'
end

-- Скорости: стандартные правила KumoMTA + наш shaping.toml, поверх — потолки прогрева из админки
-- и настройки внешних релеев. Путь перечитывается раз в минуту (Ttl), правки применяются сами.
local shaping_config = shaping:setup { '/opt/kumomta/etc/policy/shaping.toml' }
kumo.on('get_egress_path_config', function(domain, egress_source, site_name)
  if SMARTHOST then
    -- тест: Mailpit без TLS, а стандартные правила требуют TLS для gmail/yandex
    return kumo.make_egress_path { enable_tls = 'Disabled' }
  end
  local params = shaping_config(domain, egress_source, site_name, true)
  local ok, cfg = pcall(node_config)
  if ok then
    local ext = (cfg.externals or {})[egress_source]
    if ext then
      params.smtp_port = ext.port
      params.enable_tls = 'Required'
      if ext.username ~= '' then
        params.smtp_auth_plain_username = ext.username
        params.smtp_auth_plain_password = { key_data = ext.password }
      end
    end
    -- потолки прогрева и тормоза умной отправки (писем в час)
    local lim = (cfg.limits or {})[egress_source]
    if lim then
      local rate
      if ext then
        for _, v in pairs(lim) do   -- у релея MX не виден — берём самый строгий потолок
          rate = rate and math.min(rate, v) or v
        end
      else
        rate = lim[mx_provider(cfg, site_name)] or lim.default
      end
      if rate then
        params.max_message_rate = string.format('%d/h', rate)
      end
    end
  end
  params.refresh_strategy = 'Ttl'
  params.refresh_interval = '1 minute'
  return kumo.make_egress_path(params)
end)

-- ---------- Запасной выход ----------
-- Письмо несколько раз подряд получило временный отказ — переводим его на запасной выход (настройка
-- «Запасной выход» своего потока в админке). Переход один раз: дальше письмо живёт по обычным повторам.
kumo.on('requeue_message', function(msg)
  local ok, cfg = pcall(node_config)
  if not ok then
    return
  end
  local tenant = msg:get_meta 'tenant' or ''
  local failover = failover_for(cfg, tenant, msg:get_meta 'pch_stream')
  if failover == '' or msg:get_meta 'pch_relay' or msg:get_meta 'pch_failover' or tenant == failover then
    return
  end
  if msg:num_attempts() < (cfg.failover_attempts or 3) then
    return
  end
  msg:set_meta('pch_failover', tenant)
  msg:set_meta('pch_exit', failover)
  msg:set_meta('tenant', failover)
end)
