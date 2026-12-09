<script setup>
import { computed, onMounted } from 'vue'
import { useAsync } from '../../composables/useAsync'
import Icon from '../ui/Icon.vue'

// Главная кабинета: что осталось настроить, цифры за 14 дней, баланс.
const props = defineProps({
  api: { type: Object, required: true },
  me: { type: Object, required: true },
  org: { type: Object, required: true },
  level: { type: Number, default: 0 },
})
const emit = defineEmits(['go'])

const domains = useAsync(() => props.api.domains())
const access = useAsync(() => props.api.access())
const stats = useAsync(() => props.api.stats({ days: 14 }))
const billing = useAsync(() => props.api.billing())
onMounted(() => {
  domains.run(); stats.run(); billing.run()
  if (props.level >= 1) access.run()
})

const verifiedDomain = computed(() => (domains.data.value || []).some((d) => d.status === 'verified'))
const hasKey = computed(() => {
  const a = access.data.value
  return !!a && ((a.api || []).some((k) => !k.revoked_at) || (a.smtp || []).some((c) => !c.disabled_at))
})
const total = computed(() => stats.data.value?.total || {})
const STEPS = computed(() => [
  { done: props.me.email_verified, title: 'Подтвердите почту', text: 'Код придёт на ' + props.me.email, tab: null },
  { done: verifiedDomain.value, title: 'Добавьте домен', text: 'Пропишите DNS-записи — подскажем, какие именно.', tab: 'domains' },
  { done: hasKey.value, title: 'Создайте ключ API или SMTP', text: 'Его вставите в настройки своего сайта или сервиса.', tab: 'access', min: 1 },
  { done: (total.value.accepted || 0) > 0, title: 'Отправьте первое письмо', text: 'Тестовое письмо можно отправить со страницы домена.', tab: 'domains' },
])
const steps = computed(() => STEPS.value.filter((s) => !s.min || props.level >= s.min))
const left = computed(() => steps.value.filter((s) => !s.done).length)
const loaded = computed(() => domains.data.value && stats.data.value && (props.level < 1 || access.data.value))

const pct = (v) => (v == null ? '—' : `${(v * 100).toFixed(v < 0.01 ? 2 : 1)}%`)
const num = (n) => (n || 0).toLocaleString('ru-RU')
const money = (v) => Number(v || 0).toLocaleString('ru-RU', { maximumFractionDigits: 2 }) + ' ₽'

const points = computed(() => stats.data.value?.points || [])
const maxY = computed(() => Math.max(1, ...points.value.map((p) => p.accepted || 0)))
const day = (t) => new Date(t).toLocaleDateString('ru-RU', { day: 'numeric', month: 'short' })
</script>

<template>
  <div>
    <div class="page-head">
      <div>
        <h1>Здравствуйте!</h1>
        <p>«{{ org.name }}» — всё главное на одной странице.</p>
      </div>
    </div>

    <div v-if="loaded && left" class="card onboarding">
      <div class="row between">
        <h2>Начало работы</h2>
        <span class="muted small">осталось {{ left }} из {{ steps.length }}</span>
      </div>
      <div class="progress"><i :style="{ width: ((steps.length - left) * 100 / steps.length) + '%' }"></i></div>
      <ol class="todo">
        <li v-for="(s, i) in steps" :key="i" :class="{ done: s.done }">
          <span class="mark">{{ s.done ? '✓' : i + 1 }}</span>
          <div class="grow">
            <b>{{ s.title }}</b>
            <div class="muted small">{{ s.text }}</div>
          </div>
          <button v-if="!s.done && s.tab" class="btn sm ghost" @click="emit('go', s.tab)">Открыть</button>
        </li>
      </ol>
    </div>

    <div class="grid kpis">
      <div class="card stat"><b>{{ num(total.accepted) }}</b>принято за 14 дней</div>
      <div class="card stat"><b>{{ pct(stats.data.value?.rates.delivery) }}</b>доставлено</div>
      <div class="card stat"><b>{{ pct(stats.data.value?.rates.bounce) }}</b>отказов</div>
      <div class="card stat"><b>{{ pct(stats.data.value?.rates.complaint) }}</b>жалоб на спам</div>
      <div v-if="billing.data.value" class="card stat clickable-card" @click="emit('go', 'billing')">
        <b>{{ money(billing.data.value.balance) }}</b>
        баланс<template v-if="billing.data.value.letters_left != null"> · ≈ {{ num(billing.data.value.letters_left) }} писем</template>
      </div>
    </div>

    <div class="card">
      <div class="row between">
        <h3>Письма по дням</h3>
        <button class="link small" @click="emit('go', 'stats')">Подробная статистика →</button>
      </div>
      <p v-if="stats.error.value" class="error">{{ stats.error.value }}</p>
      <div v-if="points.length" class="bars" role="img" aria-label="Принято писем по дням за 14 дней">
        <div v-for="p in points" :key="p.t" class="bar-col" :title="`${day(p.t)}: принято ${num(p.accepted)}, доставлено ${num(p.delivered)}`">
          <i :style="{ height: Math.max(2, (p.accepted || 0) * 100 / maxY) + '%' }"></i>
          <span>{{ day(p.t) }}</span>
        </div>
      </div>
      <div v-else-if="stats.data.value" class="empty"><b>Писем пока не было</b>Здесь появится график, как только начнёте отправлять.</div>
    </div>

    <div class="grid shortcuts">
      <button class="card shortcut" @click="emit('go', 'messages')"><Icon name="mail" /> Журнал писем</button>
      <button class="card shortcut" @click="emit('go', 'templates')"><Icon name="template" /> Шаблоны</button>
      <button class="card shortcut" @click="emit('go', 'preflight')"><Icon name="check" /> Проверить письмо</button>
      <button v-if="level >= 1" class="card shortcut" @click="emit('go', 'access')"><Icon name="key" /> Ключи и SMTP</button>
    </div>
  </div>
</template>

<style scoped>
.onboarding h2 { margin: 0 0 10px; }
.todo { list-style: none; padding: 0; margin: 14px 0 0; display: flex; flex-direction: column; gap: 4px; }
.todo li { display: flex; align-items: center; gap: 14px; padding: 10px 4px; border-top: 1px solid var(--border); }
.todo li:first-child { border-top: 0; }
.todo .mark { flex: none; width: 28px; height: 28px; border-radius: 50%; display: inline-flex; align-items: center; justify-content: center; font-weight: 700; font-size: 13px; background: var(--accent-soft); color: var(--accent-dark); }
.todo li.done .mark { background: var(--ok-soft); color: var(--ok); }
.todo li.done b { color: var(--muted); text-decoration: line-through; font-weight: 500; }
.kpis { grid-template-columns: repeat(auto-fill, minmax(170px, 1fr)); margin-top: 0; }
.clickable-card { cursor: pointer; }
.clickable-card:hover { border-color: #b9ccff; }
.bars { display: flex; align-items: flex-end; gap: 6px; height: 170px; padding-top: 10px; }
.bar-col { flex: 1; display: flex; flex-direction: column; align-items: center; justify-content: flex-end; height: 100%; min-width: 0; }
.bar-col i { width: 100%; max-width: 34px; background: var(--accent); border-radius: 4px 4px 0 0; transition: background .15s; }
.bar-col:hover i { background: var(--accent-dark); }
.bar-col span { font-size: 11px; color: var(--muted); margin-top: 6px; white-space: nowrap; }
@media (max-width: 700px) { .bar-col span { display: none; } }
.shortcuts { grid-template-columns: repeat(auto-fill, minmax(190px, 1fr)); }
.shortcut { display: flex; align-items: center; gap: 10px; font: inherit; font-weight: 600; color: var(--text); cursor: pointer; text-align: left; margin: 0; }
.shortcut:hover { border-color: #b9ccff; color: var(--accent-dark); }
.shortcut .ico { color: var(--accent); }
</style>
