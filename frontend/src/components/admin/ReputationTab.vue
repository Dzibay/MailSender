<script setup>
import { computed, onMounted, reactive, ref } from 'vue'
import { adminApi } from '../../api/admin'
import { useAsync } from '../../composables/useAsync'

// Страница «Репутация»: чёрные списки, PTR, попадание во «Входящие», Google Postmaster.
const data = useAsync(() => adminApi.reputation())
const action = useAsync((fn) => fn())
const notice = ref('')
onMounted(() => data.run())

const PROVIDERS = { google: 'Gmail', mailru: 'Mail.ru', yandex: 'Яндекс', outlook: 'Outlook', other: 'другой' }
const RESULT = { inbox: 'Входящие', spam: 'Спам', missing: 'не дошло', pending: 'ждём', error: 'не отправлено' }
const resultBadge = (r) => ({ inbox: 'delivered', spam: 'failed', missing: 'failed', pending: 'deferred' })[r] || ''
const fmt = (d) => (d ? new Date(d).toLocaleString('ru-RU') : '—')
const shortList = (l) => l.split('.').slice(0, -1).join('.') || l

function cell(row, list) {
  return row.dnsbl.find((d) => d.list === list)
}
function cellText(c) {
  if (!c) return '—'
  if (c.listed) return 'В СПИСКЕ'
  return c.response ? '?' : 'чисто'
}
const listedCount = computed(() => {
  const d = data.data.value
  if (!d) return 0
  return [...d.ips, ...d.domains].reduce((s, r) => s + r.dnsbl.filter((x) => x.listed).length, 0)
})

async function run(fn, text) {
  const res = await action.run(fn)
  if (res) {
    notice.value = typeof text === 'function' ? text(res) : text
    data.run()
  }
}
const dnsblCheck = () => run(adminApi.dnsblCheck, (r) => `Проверено ${r.checked} записей, в списках: ${r.listed}.`)
const placementRun = () => run(adminApi.placementRun, (r) => (r.sent
  ? `Отправлено ${r.sent} проверочных писем. Результаты — через 5–60 минут (проверка каждые 5 минут).`
  : { no_system_mail: 'Не настроена служебная почта (вкладка «Настройки»).', no_mailboxes: 'Добавьте хотя бы один ящик.' }[r.reason] || 'Ничего не отправлено.'))
const placementCheck = () => run(adminApi.placementCheck, (r) => `Ожидают проверки: ${r.pending}, найдено сейчас: ${r.found}.`)
const googleFetch = () => run(adminApi.googleFetch, (r) => (r.ok ? `Google: доменов ${r.domains}, записей ${r.saved}.` : `Google: ${r.reason}`))

// ---------- ящики ----------
const emptyBox = () => ({ id: null, provider: 'google', email: '', imap_host: '', imap_port: 993, username: '', password: '', enabled: true })
const box = reactive(emptyBox())
const boxOpen = ref(false)
function editBox(b) {
  Object.assign(box, emptyBox(), b ? { ...b, password: '' } : {})
  boxOpen.value = true
}
async function saveBox() {
  const body = { ...box, imap_host: box.imap_host || data.data.value.imap_hosts[box.provider] || '' }
  if (await action.run(() => adminApi.saveMailbox(box.id, body))) {
    boxOpen.value = false
    data.run()
  }
}
async function removeBox(b) {
  if (confirm(`Удалить ящик ${b.email}? История проверок по нему тоже удалится.`)) {
    if (await action.run(() => adminApi.deleteMailbox(b.id))) data.run()
  }
}
const checkBox = (b) => run(() => adminApi.checkMailbox(b.id), (r) => `${b.email}: ${r.text}`)

const matrix = computed(() => {
  const rows = data.data.value?.placement.matrix || []
  const exits = [...new Set(rows.map((r) => r.exit))]
  const provs = [...new Set(rows.map((r) => r.provider))]
  return { exits, provs, get: (e, p) => rows.find((r) => r.exit === e && r.provider === p) }
})
const inboxPct = (r) => {
  const n = r.inbox + r.spam + r.missing
  return n ? Math.round((r.inbox * 100) / n) : 0
}
const pct = (v) => (v == null ? '—' : `${(v * 100).toFixed(v < 0.01 ? 2 : 0)}%`)
</script>

<template>
  <section>
    <p v-if="notice" class="notice">{{ notice }}</p>
    <p v-if="action.error.value || data.error.value" class="error">{{ action.error.value || data.error.value }}</p>

    <template v-if="data.data.value">
      <div class="row between">
        <h2>Чёрные списки <span v-if="listedCount" class="badge failed">{{ listedCount }}</span></h2>
        <button class="btn ghost" :disabled="action.loading.value" @click="dnsblCheck">Проверить сейчас</button>
      </div>
      <p class="muted small">Раз в час. «?» — список не ответил (Spamhaus и URIBL отклоняют запросы через публичные DNS:
        для них на сервере нужен свой резолвер, например unbound).</p>
      <table v-if="data.data.value.ips.length">
        <tr><th>IP</th><th>PTR</th><th v-for="l in data.data.value.ip_lists" :key="l" class="small">{{ shortList(l) }}</th></tr>
        <tr v-for="a in data.data.value.ips" :key="a.id">
          <td><b>{{ a.ip }}</b><div class="muted small">{{ a.pool || 'без пула' }} · {{ a.status }}</div></td>
          <td><span class="badge" :class="a.ptr_ok ? 'delivered' : a.ptr_ok === false ? 'failed' : ''">
            {{ a.ptr_ok ? 'ок' : a.ptr_ok === false ? 'не сходится' : '—' }}</span>
            <div class="muted small">{{ a.ptr_name }}</div></td>
          <td v-for="l in data.data.value.ip_lists" :key="l" :title="cell(a, l)?.response || ''">
            <span class="badge" :class="cell(a, l)?.listed ? 'failed' : cell(a, l)?.response ? 'deferred' : ''">{{ cellText(cell(a, l)) }}</span>
          </td>
        </tr>
      </table>
      <p v-else class="muted">IP ещё не добавлены.</p>
      <table v-if="data.data.value.domains.length">
        <tr><th>Домен</th><th v-for="l in data.data.value.domain_lists" :key="l" class="small">{{ shortList(l) }}</th></tr>
        <tr v-for="d in data.data.value.domains" :key="d.id">
          <td><b>{{ d.domain }}</b><div class="muted small">{{ d.org_name }}</div></td>
          <td v-for="l in data.data.value.domain_lists" :key="l" :title="cell(d, l)?.response || ''">
            <span class="badge" :class="cell(d, l)?.listed ? 'failed' : cell(d, l)?.response ? 'deferred' : ''">{{ cellText(cell(d, l)) }}</span>
          </td>
        </tr>
      </table>

      <div class="row between">
        <h2>Попадание во «Входящие»</h2>
        <div class="row">
          <button class="btn ghost" :disabled="action.loading.value" @click="placementRun">Отправить проверку</button>
          <button class="btn ghost" :disabled="action.loading.value" @click="placementCheck">Проверить ящики</button>
        </div>
      </div>
      <p class="muted small">С каждого выхода (IP и внешние сервисы) уходит письмо в каждый ящик, затем по IMAP смотрим,
        где оно: «Входящие», «Спам» или не дошло. Письма уходят от служебного адреса (вкладка «Настройки»),
        проверочные письма из ящиков удаляются. Два плохих результата подряд — тревога.</p>
      <table v-if="matrix.exits.length">
        <tr><th>Выход</th><th v-for="p in matrix.provs" :key="p">{{ PROVIDERS[p] || p }}</th></tr>
        <tr v-for="e in matrix.exits" :key="e">
          <td><code>{{ e }}</code></td>
          <td v-for="p in matrix.provs" :key="p">
            <template v-if="matrix.get(e, p)">
              <span class="badge" :class="resultBadge(matrix.get(e, p).last)">{{ RESULT[matrix.get(e, p).last] }}</span>
              <div class="muted small">за 7 дней во «Входящих» {{ inboxPct(matrix.get(e, p)) }}%
                ({{ matrix.get(e, p).inbox }}/{{ matrix.get(e, p).spam }}/{{ matrix.get(e, p).missing }})</div>
            </template>
            <span v-else class="muted">—</span>
          </td>
        </tr>
      </table>
      <p v-else class="muted">Проверок ещё не было.</p>

      <h3>Ящики</h3>
      <p class="muted small">Нужен пароль приложения (Gmail, Яндекс, Mail.ru) и включённый IMAP в настройках ящика.
        Для Outlook IMAP с паролем работает не у всех аккаунтов.</p>
      <table v-if="data.data.value.mailboxes.length">
        <tr><th>Ящик</th><th>Провайдер</th><th>IMAP</th><th>Проверка входа</th><th></th></tr>
        <tr v-for="b in data.data.value.mailboxes" :key="b.id" :class="{ off: !b.enabled }">
          <td>{{ b.email }}</td><td>{{ PROVIDERS[b.provider] || b.provider }}</td>
          <td class="small">{{ b.imap_host }}:{{ b.imap_port }}</td>
          <td class="small"><span v-if="b.last_check_at" :class="b.last_check_ok ? '' : 'danger'">{{ b.last_check_text }}</span>
            <span v-else class="muted">не проверяли</span></td>
          <td>
            <button class="link" @click="checkBox(b)">Проверить вход</button>
            <button class="link" @click="editBox(b)">Изменить</button>
            <button class="link danger" @click="removeBox(b)">Удалить</button>
          </td>
        </tr>
      </table>
      <button v-if="!boxOpen" class="btn ghost" @click="editBox(null)">Добавить ящик</button>
      <form v-else class="card row wrap" @submit.prevent="saveBox">
        <select v-model="box.provider"><option v-for="(l, k) in PROVIDERS" :key="k" :value="k">{{ l }}</option></select>
        <input v-model="box.email" type="email" placeholder="Адрес" required />
        <input v-model="box.imap_host" :placeholder="data.data.value.imap_hosts[box.provider] || 'IMAP-сервер'" />
        <input v-model.number="box.imap_port" type="number" class="short" />
        <input v-model="box.username" placeholder="Логин (если не адрес)" />
        <input v-model="box.password" type="password" :placeholder="box.id ? 'Пароль (пусто — не менять)' : 'Пароль приложения'" :required="!box.id" autocomplete="new-password" />
        <label class="inline"><input v-model="box.enabled" type="checkbox" /> включён</label>
        <button class="btn" :disabled="action.loading.value">Сохранить</button>
        <button type="button" class="link" @click="boxOpen = false">Отмена</button>
      </form>

      <details>
        <summary class="muted small">Последние проверки</summary>
        <table>
          <tr><th>Когда</th><th>Выход</th><th>Ящик</th><th>Результат</th><th>Письмо</th></tr>
          <tr v-for="t in data.data.value.placement.recent" :key="t.id">
            <td>{{ fmt(t.sent_at) }}</td><td><code>{{ t.exit }}</code></td><td>{{ t.email }}</td>
            <td><span class="badge" :class="resultBadge(t.result)">{{ RESULT[t.result] || t.result }}</span>
              <span class="muted small"> {{ t.folder }}</span></td>
            <td class="small">{{ t.message_id || '—' }}</td>
          </tr>
        </table>
      </details>

      <div class="row between">
        <h2>Постмастеры</h2>
        <button v-if="data.data.value.google_configured" class="btn ghost" :disabled="action.loading.value" @click="googleFetch">Обновить Google</button>
      </div>
      <p v-if="!data.data.value.google_configured" class="muted small">Google Postmaster Tools не подключён: укажите OAuth
        client ID, secret и refresh token во вкладке «Настройки» (домены подтверждаются в самом Postmaster Tools).</p>
      <table v-if="data.data.value.google.length">
        <tr><th>Домен (Gmail)</th><th>День</th><th>Репутация</th><th>Жалобы</th><th>SPF / DKIM / DMARC</th><th>IP</th></tr>
        <tr v-for="g in data.data.value.google" :key="g.domain">
          <td>{{ g.domain }}</td><td>{{ g.day }}</td>
          <td><span class="badge" :class="{ HIGH: 'delivered', MEDIUM: 'deferred', LOW: 'failed', BAD: 'failed' }[g.reputation]">{{ g.reputation || '—' }}</span></td>
          <td :class="{ danger: g.spam_ratio > 0.003 }">{{ pct(g.spam_ratio) }}</td>
          <td class="small">{{ pct(g.spf) }} / {{ pct(g.dkim) }} / {{ pct(g.dmarc) }}</td>
          <td class="small"><div v-for="r in g.ip_reputations" :key="r.reputation">{{ r.reputation }}: {{ r.ipCount }}</div></td>
        </tr>
      </table>
      <p class="muted small">Mail.ru и Яндекс: статистика по домену — в кабинетах
        <a href="https://postmaster.mail.ru/" target="_blank" rel="noopener">postmaster.mail.ru</a> и
        <a href="https://postoffice.yandex.ru/" target="_blank" rel="noopener">postoffice.yandex.ru</a>
        (письма уже размечены заголовками X-Postmaster-Msgtype и Feedback-ID).</p>
    </template>
  </section>
</template>
