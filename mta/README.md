# Почтовый узел (KumoMTA)

Узел принимает письма (SMTP 587/465 от клиентов и HTTP-inject от нашего backend),
подписывает DKIM ключом домена клиента и отправляет с IP нужного пула.
Всё про клиентов, домены, ключи и IP хранит backend — узел спрашивает его по HTTP (`/api/mta/*`) и кэширует ответы.

```
клиент ──SMTP 587──► KumoMTA ──► mail.ru / gmail / …
backend ─HTTPS 8443─► Caddy ─► KumoMTA:8000 (inject)
KumoMTA ──HTTPS──► backend /api/mta/auth|dkim|config|events
```

Файлы: `policy/init.lua` — вся логика, `policy/shaping.toml` — скорости по провайдерам (прогрев),
`Caddyfile` — сертификат и HTTPS-вход, `docker-compose.test.yml` — локальный стенд с Mailpit.

## Запуск узла в бою

1. **DNS и PTR.** У каждого IP узла: PTR → `mtaN.pochtar.org` (у Timeweb — в панели или через поддержку),
   A-запись `mtaN.pochtar.org` → основной IP. Для всех IP — свой PTR (`mtaN-2.pochtar.org` и т. д.) с совпадающей A-записью.
   SPF домена `bounce.pochtar.org`: `v=spf1 ip4:<IP1> ip4:<IP2> … -all`.
2. **В админке** (вкладка «Серверы и IP»): добавить узел с именем `mtaN` и адресом `https://mtaN.pochtar.org:8443`,
   добавить его IP с PTR, пулом (`transactional` / `bulk`) и статусом `warmup`.
3. **На сервере узла:** установить Docker, скопировать папку `mta/`, затем
   `cp .env.example .env` → заполнить `MTA_NODE_NAME`, `MTA_HOSTNAME`, `BACKEND_IP`, `MTA_SECRET` (тот же, что на веб-сервере).
4. `docker compose up -d caddy` → дождаться сертификата (`docker compose logs caddy`, строка `certificate obtained`),
   затем `docker compose up -d`. KumoMTA перечитывает сертификат сам раз в 5 минут, продление — без перезапуска.
5. Открыть порты: 25 исходящий (у Timeweb разблокировать через поддержку), входящие 25 (отказы и жалобы на bounce-домены), 80, 587, 465, 8443.
6. Проверить: в админке у узла появится «last seen»; тестовое письмо из вкладки «Домены» → дошло, в заголовках `dkim=pass`.

## Проверка политики после правки

```sh
docker compose exec kumomta /opt/kumomta/sbin/kumod --policy /opt/kumomta/etc/policy/init.lua --validate
docker compose restart kumomta
```

`shaping.toml` перечитывается сам, `init.lua` — после перезапуска (очередь на диске не теряется).

## Прогрев (этап 1 — вручную)

Потолки скорости на IP × провайдер — в `policy/shaping.toml`, план поднятия — там же в комментарии.
Новый IP: статус `warmup`, небольшой вес (`weight`) в пуле рядом с прогретыми. Раз в 2–3 дня, если отказов
и жалоб не прибавилось, поднимаем потолки и вес. С этапа 5 это будет делать backend сам.

## Локальный стенд

```sh
cd mta
docker compose -f docker-compose.test.yml up -d
```

- Backend на компьютере: `MTA_SECRET=local-mta-secret`, `MTA_API_URL=http://127.0.0.1:18000` в корневом `.env`, `python run_api.py`.
- В админке: узел `mta-test` (адрес `http://127.0.0.1:18000`) и по IP на пул: `127.0.0.1` → `transactional`,
  `127.0.0.2` → `bulk` (в тесте IP не привязываются). Без IP в пуле письма ждут в очереди.
- Домен клиента в тесте подтверждаем галочкой «вручную» — реальных DNS-записей нет.
- SMTP: `localhost:2587`, STARTTLS (самоподписанный сертификат), логин/пароль из вкладки «Доступы».
- Все письма ловит Mailpit: http://localhost:8025. Наружу ничего не уходит.

## Ограничения сейчас

- **Порт 465 и AUTH LOGIN** есть только в dev-образе: `KUMO_IMAGE=ghcr.io/kumocorp/kumomta:main`, `MTA_IMPLICIT_TLS=1`.
  В `:latest` — только 587 + AUTH PLAIN (его поддерживают все библиотеки, в т. ч. nodemailer и PHPMailer).
- **Дневной лимит для SMTP** пока проверяется только через статус организации (пауза). Для API — полностью.
- **Входящие отказы** (письма-возвраты на `bounce@…`) и FBL — этап 2. Сейчас учитываются только синхронные отказы при отправке.
