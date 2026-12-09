<script setup>
import { computed, onMounted, ref } from 'vue'
import { adminApi } from '../../api/admin'
import { useAsync } from '../../composables/useAsync'
import Icon from '../ui/Icon.vue'

// Главная админки: цифры за сегодня, тревоги с кнопкой «исправить», прогрев IP, короткая схема потоков.
const emit = defineEmits(['go', 'alerts'])
const dash = useAsync(() => adminApi.dashboard())
const action = useAsync((fn) => fn())
const notice = ref('')
async function load() {
  const res = await dash.run()
  if (res) emit('alerts', res.alerts.length)
}
onMounted(load)

const d = computed(() => dash.data.value)
const num = (n) => (n || 0).toLocaleString('ru-RU')
const money = (v) => Number(v || 0).toLocaleString('ru-RU', { maximumFractionDigits: 0 }) + ' ₽'
const pct = (a, b) => (b ? `${((a * 100) / b).toFixed(1)}%` : '—')
const delta = computed(() => {
  if (!d.value || !d.value.yesterday_accepted) return null
  return Math.round(((d.value.today.accepted - d.value.yesterday_accepted) * 100) / d.value.yesterday_accepted)
})
const fmt = (t) => new Date(t).toLocaleString('ru-RU', { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' })

// тревога → где её чинить
const FIX = {
  org_autopause: ['clients', 'Клиенты'], org_bad: ['clients', 'Клиенты'], domain_dns_broken: ['domains', 'Домены'],
  dnsbl: ['reputation', 'Репутация'], ptr: ['infra', 'IP и прогрев'], placement: ['reputation', 'Репутация'],
  postmaster: ['reputation', 'Репутация'], server_install: ['flow', 'Серверы'], exit_blocked: ['exits', 'Правила и блоки'],
  exit_throttled: ['exits', 'Правила и блоки'], ip_warmed: ['flow', 'Схема'], warmup: ['infra', 'IP и прогрев'],
  bounce_spike: ['stats', 'Статистика'], complaint_spike: ['stats', 'Статистика'], ip_blocked: ['exits', 'Правила и блоки'],
  webhook_disabled: ['webhooks', 'Вебхуки'],
}
const LEVEL = { critical: 'bad', warning: 'warn', info: 'info' }
async function resolve(a) {
  if (await action.run(() => adminApi.resolveAlert(a.id))) load()
}
async function telegramTest() {
  const res = await action.run(() => adminApi.telegramTest())
  if (res) notice.value = res.ok ? 'Сообщение в Telegram отправлено.' : 'Не дошло: проверьте токен, релей и получателей в настройках.'
}
async function alertTest() {
  if (await action.run(() => adminApi.alertTest())) { notice.value = 'Тестовая тревога создана.'; load() }
}

// короткая схема: поток → выходы с долями
const STREAM_C = { transactional: '#1F5EFF', bulk: '#0F9D8A' }
const exitTitle = (name) => d.value?.flow.exits.find((e) => e.exit === name)?.title || name
const shares = (s) => {
  const sum = s.links.reduce((a, l) => a + l.weight, 0) || 1
  return s.links.map((l) => ({ exit: l.exit, pct: Math.round((l.weight * 100) / sum) }))
}
</script>

<template>
  <div>
    <div class="page-head">
      <div>
        <h1>Обзор</h1>
        <p>Что происходит сегодня и что требует внимания.</p>
      </div>
      <button class="btn ghost" :disabled="dash.loading.value" @click="load"><Icon name="refresh" :size="16" /> Обновить</button>
    </div>
    <p v-if="dash.error.value" class="error">{{ dash.error.value }}</p>
    <p v-if="action.error.value" class="error">{{ action.error.value }}</p>
    <p v-if="notice" class="notice small">{{ notice }}</p>

    <template v-if="d">
      <div class="grid kpis">
        <div class="card stat"><b>{{ num(d.today.accepted) }}</b>отправлено сегодня
          <div v-if="delta !== null" class="delta" :class="delta >= 0 ? 'up' : 'down'">{{ delta >= 0 ? '+' : '' }}{{ delta }}% к вчера на это время</div></div>
        <div class="card stat"><b>{{ num(d.today.delivered) }}</b>доставлено · {{ pct(d.today.delivered, d.today.accepted) }}</div>
        <div class="card stat" :class="{ alarm: d.today.accepted && d.today.bounced / d.today.accepted > 0.05 }">
          <b>{{ num(d.today.bounced) }}</b>отказов · {{ pct(d.today.bounced, d.today.accepted) }}</div>
        <div class="card stat" :class="{ alarm: d.today.accepted && d.today.complained / d.today.accepted > 0.001 }">
          <b>{{ num(d.today.complained) }}</b>жалоб на спам</div>
        <div class="card stat"><b>{{ money(d.money.paid) }}</b>оплачено сегодня · списано {{ money(d.money.charged) }}</div>
      </div>

      <div class="cols-2">
        <div class="card">
          <div class="row between">
            <h2>Тревоги <span v-if="d.alerts.length" class="badge bad">{{ d.alerts.length }}</span></h2>
          </div>
          <div v-if="!d.alerts.length" class="empty"><b>Всё спокойно</b>Открытых тревог нет.</div>
          <div v-for="a in d.alerts" :key="a.id" class="alert-row">
            <span class="badge" :class="LEVEL[a.level] || 'info'"><Icon name="alert" :size="13" /></span>
            <div class="alert-body">
              <div class="small">{{ a.text }}</div>
              <div class="row alert-actions">
                <span class="muted small">{{ fmt(a.created_at) }}</span>
                <button v-if="FIX[a.kind]" class="btn ghost sm" @click="emit('go', FIX[a.kind][0])">Исправить: {{ FIX[a.kind][1] }} →</button>
                <button class="link small" title="Отметить решённой" @click="resolve(a)">Закрыть</button>
              </div>
            </div>
          </div>
          <div class="row tests">
            <button class="link small" @click="telegramTest">Проверить Telegram</button>
            <button class="link small" @click="alertTest">Создать тестовую тревогу</button>
          </div>
        </div>

        <div class="card">
          <div class="row between">
            <h2>Куда идут письма</h2>
            <button class="link small" @click="emit('go', 'flow')">Схема →</button>
          </div>
          <div v-for="s in d.flow.streams" :key="s.key" class="mini">
            <div class="row between"><b :style="{ color: STREAM_C[s.stream] }">{{ s.title }}</b><span class="muted small">{{ num(s.per_hour) }}/ч</span></div>
            <div class="small muted">клиентов {{ num(s.clients) }} · сегодня {{ num(s.today) }} · за неделю {{ num(s.week) }}</div>
            <div class="stack">
              <i v-for="(x, k) in shares(s)" :key="x.exit" :style="{ width: x.pct + '%', opacity: 1 - k * 0.22, background: STREAM_C[s.stream] }"
                 :title="`${exitTitle(x.exit)}: ${x.pct}%`"></i>
            </div>
            <div class="small muted">
              <span v-for="(x, k) in shares(s)" :key="x.exit">{{ k ? ' · ' : '' }}{{ exitTitle(x.exit) }} {{ x.pct }}%</span>
            </div>
          </div>
          <div class="kv counts">
            <dt>Серверы на связи</dt><dd :class="{ danger: d.counts.nodes_alive < d.counts.nodes }">{{ d.counts.nodes_alive }} из {{ d.counts.nodes }}</dd>
            <dt>IP в работе и прогреве</dt><dd>{{ d.counts.ips }}</dd>
            <dt>Запасной · транзакц.</dt><dd>{{ d.flow.failover?.transactional ? exitTitle(d.flow.failover.transactional) : 'не задан' }}</dd>
            <dt>Запасной · массовый</dt><dd>{{ d.flow.failover?.bulk ? exitTitle(d.flow.failover.bulk) : 'не задан' }}</dd>
            <dt>Клиентов</dt><dd>{{ d.counts.orgs }}</dd>
          </div>
        </div>
      </div>

      <div class="card">
        <div class="row between">
          <h2>Прогрев IP</h2>
          <button class="link small" @click="emit('go', 'infra')">Потолки прогрева →</button>
        </div>
        <div v-if="!d.warmup.length" class="empty"><b>Сейчас ничего не греется</b>Новый сервер отправляется на прогрев кнопкой на странице «Серверы и потоки».</div>
        <div v-else class="table-wrap">
          <table>
            <tr><th>IP</th><th>Сервер · пул</th><th>День</th><th>Сегодня доставлено</th><th>До цели {{ num(d.warmup_target) }}/ч</th></tr>
            <tr v-for="w in d.warmup" :key="w.id">
              <td><code>{{ w.ip }}</code><div v-if="w.ptr_ok === false" class="small danger">PTR не настроен</div></td>
              <td class="small">{{ w.node || '—' }} · {{ w.pool }}</td>
              <td>{{ w.day || '—' }}</td>
              <td>{{ num(w.sent_today) }}</td>
              <td style="min-width: 160px"><div class="progress"><i :style="{ width: w.progress + '%' }"></i></div>
                <span class="small muted">{{ w.progress }}%</span></td>
            </tr>
          </table>
        </div>
      </div>
    </template>
  </div>
</template>

<style scoped>
.kpis { grid-template-columns: repeat(auto-fill, minmax(150px, 1fr)); margin-top: 0; }
.delta.up { color: var(--ok); }
.delta.down { color: var(--danger); }
.stat.alarm { border-color: #f4b7bb; background: var(--danger-soft); }
.alert-row { display: flex; align-items: flex-start; gap: 10px; padding: 10px 0; border-top: 1px solid var(--border); }
.alert-body { flex: 1; min-width: 0; }
.alert-actions { flex-wrap: wrap; gap: 10px; margin-top: 6px; }
.tests { margin-top: 12px; gap: 16px; }
.mini { padding: 10px 0; border-top: 1px solid var(--border); }
.mini:first-of-type { border-top: 0; }
.stack { display: flex; height: 10px; border-radius: 99px; overflow: hidden; background: #e6ecf8; margin: 6px 0; gap: 2px; }
.stack i { display: block; height: 100%; }
.counts { margin-top: 12px; padding-top: 12px; border-top: 1px solid var(--border); }
h2 .badge { vertical-align: middle; }
</style>
