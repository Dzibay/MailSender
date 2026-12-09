// Cloudflare Worker — мост к api.telegram.org (из РФ-хостинга он часто недоступен).
// Деплой: dash.cloudflare.com → Workers → Create → вставить → Deploy. URL → TELEGRAM_API_BASE в .env.
// Если Bot Fight Mode включён — notify.py уже шлёт браузерный User-Agent.
export default {
  async fetch(request) {
    const url = new URL(request.url)
    const target = new URL(url.pathname + url.search, 'https://api.telegram.org')
    const headers = new Headers(request.headers)
    headers.delete('host')
    const init = { method: request.method, headers, redirect: 'follow' }
    if (request.method !== 'GET' && request.method !== 'HEAD') init.body = request.body
    return fetch(target.toString(), init)
  },
}
