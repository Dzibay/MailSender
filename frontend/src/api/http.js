import { clearAdminSession, clearSession, getAdminSession, getSession } from '../composables/useSession'

// Код из backend (detail) → текст для человека. Добавлять сюда при каждом новом DomainError.
export const ERRORS = {
  network: 'Нет связи с сервером. Проверьте интернет и попробуйте ещё раз.',
  bad_ip: 'Нужен внешний IPv4-адрес сервера, например 203.0.113.10.',
  bad_hostname: 'Имя узла — домен вида mta2.example.ru.',
  install_running: 'Установка на этот сервер уже идёт.',
  ip_taken: 'Этот IP уже подключён к другому узлу.',
  mta_files_missing: 'На платформе нет файлов почтового узла — обновите backend.',
  server: 'Что-то пошло не так. Попробуйте позже.',
  invalid: 'Проверьте заполнение полей.',
  bad_setting: 'Какое-то значение не подходит: проверьте числа, адреса и выбранный выход.',
  unauthorized: 'Войдите заново.',
  forbidden: 'Недостаточно прав.',
  not_found: 'Не найдено.',
  too_many: 'Слишком много попыток. Подождите несколько минут.',
  password: 'Неверный пароль.',
  admin_off: 'Вход в админку выключен: не задан ADMIN_PASSWORD.',
  bad_credentials: 'Неверная почта или пароль.',
  blocked: 'Учётная запись заблокирована.',
  email_taken: 'Эта почта уже зарегистрирована.',
  weak_password: 'Пароль слишком короткий — нужно не меньше 10 символов.',
  registration_closed: 'Регистрация сейчас закрыта. Напишите нам, чтобы получить доступ.',
  bad_domain: 'Некорректный домен. Пример: brand.ru',
  domain_taken: 'Этот домен уже добавлен.',
  bad_stream: 'Поток должен быть transactional или bulk.',
  stream_mismatch: 'Этот ключ выдан для другого потока.',
  domain_not_verified: 'Домен отправителя не подтверждён: проверьте DNS-записи.',
  domain_not_allowed: 'Этому ключу нельзя отправлять с такого домена.',
  empty_body: 'Нужен текст письма: html или text.',
  too_many_recipients: 'Слишком много получателей в одном запросе (максимум 50).',
  too_large: 'Письмо слишком большое.',
  bad_header: 'Недопустимый заголовок письма.',
  org_paused: 'Отправка для этого клиента приостановлена.',
  daily_limit: 'Достигнут дневной лимит писем.',
  preflight_failed: 'Рассылка не прошла проверку перед отправкой: исправьте письмо.',
  no_balance: 'Не хватает денег на балансе. Пополните баланс.',
  template_not_found: 'Шаблон не найден (проверьте имя и номер версии).',
  bad_slug: 'Имя шаблона для API: латиница, цифры, «-» и «_», до 64 символов; нужно и название.',
  slug_taken: 'Шаблон с таким именем уже есть.',
  bad_send_at: 'Время отправки: дата в формате ISO 8601 не дальше 7 дней или "optimal".',
  pay_off: 'Оплата пока не подключена. Напишите нам.',
  pay_failed: 'Платёжная система не ответила. Попробуйте позже.',
  bad_amount: 'Недопустимая сумма пополнения.',
  tariff_in_use: 'Тариф назначен клиентам — сначала смените им тариф.',
  mta_unavailable: 'Почтовый сервер недоступен. Письмо в очереди, отправим позже.',
  suppressed: 'Все получатели в списке подавления (отписались, жаловались или адрес не существует).',
  bad_email: 'Некорректный адрес почты.',
  bad_url: 'Некорректный адрес: нужен https://…',
  too_soon: 'Код уже отправлен. Новый можно запросить через минуту.',
  bad_code: 'Неверный или просроченный код.',
  mail_off: 'Не получилось отправить письмо: почта платформы пока не настроена.',
  ticket_expired: 'Время на ввод кода вышло. Войдите заново.',
  email_not_verified: 'Сначала подтвердите почту — код придёт на неё.',
  already_member: 'Этот человек уже в организации.',
  invite_invalid: 'Приглашение не найдено или устарело.',
  invite_other_email: 'Приглашение выслано на другую почту. Войдите под ней.',
  last_owner: 'Нельзя убрать последнего владельца.',
  node_unreachable: 'Почтовый узел не отвечает.',
  mta_error: 'Почтовый узел отклонил команду.',
  no_nodes: 'Нет включённых почтовых узлов.',
  unknown_exit: 'Такого выхода нет.',
  exit_not_for_org: 'Личный сервер клиента можно указать только в правиле этого клиента.',
  exit_enabled: 'Сначала выключите выход: в его очереди могут быть письма.',
  already_exists: 'Такое имя уже занято.',
}

export class ApiError extends Error {
  constructor(code, status) {
    super(code)
    this.code = code
    this.status = status
  }
}

export const errorText = (error) => ERRORS[error?.code] || ERRORS.server

export async function request(path, options = {}) {
  const headers = { ...(options.headers || {}) }
  const isForm = options.body instanceof FormData
  if (!isForm && !headers['Content-Type']) headers['Content-Type'] = 'application/json'
  const isAdmin = path.startsWith('/api/admin/')
  const session = isAdmin ? getAdminSession() : getSession()
  if (session && headers.Authorization === undefined) headers.Authorization = `Bearer ${session}`
  let response
  try {
    response = await fetch(path, { cache: 'no-store', ...options, headers })
  } catch {
    throw new ApiError('network', 0)
  }
  const body = await response.json().catch(() => ({}))
  if (response.status === 401 && session && !path.endsWith('/login')) {
    if (isAdmin) clearAdminSession()
    else clearSession()
  }
  if (!response.ok) {
    const code = typeof body.detail === 'string' ? body.detail : response.status === 422 ? 'invalid' : 'server'
    const err = new ApiError(code, response.status)
    if (body.preflight) err.preflight = body.preflight
    throw err
  }
  return body
}

export const post = (path, payload) => request(path, { method: 'POST', body: JSON.stringify(payload ?? {}) })
