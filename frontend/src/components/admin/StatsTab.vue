<script setup>
import { computed, onMounted, reactive, ref } from 'vue'
import { adminApi } from '../../api/admin'
import { useAsync } from '../../composables/useAsync'

// scoped — кабинет клиента: одна организация, api = orgApi(id), без выбора клиента и админских кнопок
const props = defineProps({
  orgs: { type: Array, default: () => [] },
  api: { type: Object, default: () => adminApi },
  scoped: Boolean,
  readonly: Boolean,
})

const filters = reactive({ org_id: '', days: 14, stream: '' })
const stats = useAsync(() => props.api.stats(filters))
onMounted(() => stats.run())

// Столбцы: доставлено (серия 1) + отказы (серия 2) стопкой, отложенные не входят — это не итог
const W = 720
const H = 200
const PAD = { l: 44, r: 8, t: 8, b: 24 }
const hover = ref(null)

const chart = computed(() => {
  const pts = stats.data.value?.points || []
  if (!pts.length) return null
  const max = Math.max(1, ...pts.map((p) => p.delivered + p.bounced + p.failed))
  const plotW = W - PAD.l - PAD.r
  const plotH = H - PAD.t - PAD.b
  const step = plotW / pts.length
  const bw = Math.max(2, Math.min(28, step - 2))
  const y = (v) => (v / max) * plotH
  const bars = pts.map((p, i) => {
    const x = PAD.l + i * step + (step - bw) / 2
    const hd = y(p.delivered)
    const hb = y(p.bounced + p.failed)
    return { p, x, bw, hd, hb, base: PAD.t + plotH, hitX: PAD.l + i * step, hitW: step }
  })
  const ticks = [0, 0.5, 1].map((f) => ({ v: Math.round(max * f), y: PAD.t + plotH - plotH * f }))
  const every = Math.ceil(pts.length / 8)
  const labels = bars.filter((_, i) => i % every === 0)
  return { bars, ticks, labels }
})

const unit = computed(() => stats.data.value?.unit)
const label = (t) => new Date(t).toLocaleString('ru-RU', unit.value === 'hour'
  ? { hour: '2-digit', minute: '2-digit' } : { day: 'numeric', month: 'short' })
const pct = (v, digits = 1) => (v == null ? '—' : `${(v * 100).toFixed(digits)}%`)
const n = (v) => (v ?? 0).toLocaleString('ru-RU')
const CLASS = {
  no_mailbox: 'нет ящика', bad_domain: 'нет домена', mailbox_full: 'ящик переполнен', spam: 'посчитали спамом',
  block: 'блок IP/домена', soft: 'временная ошибка', hard: 'постоянная ошибка', '': 'без класса',
}
</script>

<template>
  <form class="card row wrap" @submit.prevent="stats.run()">
    <select v-if="!props.scoped" v-model="filters.org_id">
      <option value="">Все клиенты</option>
      <option v-for="o in props.orgs" :key="o.id" :value="o.id">{{ o.name }}</option>
    </select>
    <select v-model="filters.stream">
      <option value="">Оба потока</option>
      <option value="transactional">transactional</option>
      <option value="bulk">bulk</option>
    </select>
    <select v-model.number="filters.days">
      <option :value="1">Сутки</option>
      <option :value="2">2 дня</option>
      <option :value="7">7 дней</option>
      <option :value="14">14 дней</option>
      <option :value="30">30 дней</option>
      <option :value="90">90 дней</option>
    </select>
    <button class="btn" :disabled="stats.loading.value">Показать</button>
  </form>
  <p v-if="stats.error.value" class="error">{{ stats.error.value }}</p>

  <template v-if="stats.data.value">
    <div class="grid">
      <div class="card stat"><b>{{ n(stats.data.value.total.accepted) }}</b>принято</div>
      <div class="card stat"><b>{{ pct(stats.data.value.rates.delivery) }}</b>доставлено</div>
      <div class="card stat"><b>{{ pct(stats.data.value.rates.bounce) }}</b>отказов</div>
      <div class="card stat"><b>{{ pct(stats.data.value.rates.complaint, 2) }}</b>жалоб</div>
      <div class="card stat"><b>{{ n(stats.data.value.total.unsubscribed) }}</b>отписок</div>
      <div class="card stat"><b>{{ n(stats.data.value.total.suppressed) }}</b>не отправлено (подавлены)</div>
      <div v-if="stats.data.value.total.opened" class="card stat"><b>{{ n(stats.data.value.total.opened) }}</b>открыли (если включено отслеживание)</div>
      <div v-if="stats.data.value.total.clicked" class="card stat"><b>{{ n(stats.data.value.total.clicked) }}</b>перешли по ссылке</div>
    </div>

    <div class="card">
      <div class="row between">
        <h2>Письма {{ unit === 'hour' ? 'по часам' : 'по дням' }}</h2>
        <div class="legend small">
          <span><i class="sw s1"></i>доставлено</span>
          <span><i class="sw s2"></i>отказ / не отправлено</span>
        </div>
      </div>
      <p v-if="!chart" class="muted">За этот период писем не было.</p>
      <div v-else class="chart-wrap">
        <svg :viewBox="`0 0 ${W} ${H}`" class="chart" role="img" aria-label="Доставлено и отказы по времени"
             @mouseleave="hover = null">
          <g class="grid-lines">
            <line v-for="t in chart.ticks" :key="t.y" :x1="PAD.l" :x2="W - PAD.r" :y1="t.y" :y2="t.y" />
            <text v-for="t in chart.ticks" :key="'l' + t.y" :x="PAD.l - 6" :y="t.y + 4" text-anchor="end">{{ n(t.v) }}</text>
          </g>
          <g v-for="(b, i) in chart.bars" :key="i">
            <rect v-if="b.hd > 0" class="s1" :x="b.x" :width="b.bw" :y="b.base - b.hd" :height="b.hd" rx="2" />
            <rect v-if="b.hb > 0" class="s2" :x="b.x" :width="b.bw" :y="b.base - b.hd - b.hb - (b.hd > 0 ? 2 : 0)"
                  :height="b.hb" rx="2" />
            <rect class="hit" :x="b.hitX" :width="b.hitW" :y="PAD.t" :height="b.base - PAD.t" @mouseenter="hover = b" />
          </g>
          <text v-for="b in chart.labels" :key="'x' + b.x" class="axis" :x="b.x + b.bw / 2" :y="H - 6"
                text-anchor="middle">{{ label(b.p.t) }}</text>
        </svg>
        <div v-if="hover" class="tip small" :style="{ left: `${(hover.x / W) * 100}%` }">
          <b>{{ label(hover.p.t) }}</b><br />
          принято {{ n(hover.p.accepted) }}<br />
          <i class="sw s1"></i>доставлено {{ n(hover.p.delivered) }}<br />
          <i class="sw s2"></i>отказ {{ n(hover.p.bounced) }}, не отправлено {{ n(hover.p.failed) }}<br />
          отложено {{ n(hover.p.deferred) }}, жалоб {{ n(hover.p.complained) }}
        </div>
      </div>
    </div>

    <div class="grid two">
      <div class="card">
        <h2>Провайдеры получателей</h2>
        <p v-if="!stats.data.value.providers.length" class="muted">Нет данных.</p>
        <table v-else>
          <tr><th>Домен</th><th>Всего</th><th>Доставлено</th><th>Отказ</th><th>В пути</th></tr>
          <tr v-for="p in stats.data.value.providers" :key="p.domain">
            <td>{{ p.domain }}</td><td>{{ n(p.total) }}</td><td>{{ n(p.delivered) }}</td>
            <td>{{ n(p.bounced) }}</td><td>{{ n(p.pending) }}</td>
          </tr>
        </table>
      </div>
      <div class="card">
        <h2>Причины отказов</h2>
        <p v-if="!stats.data.value.bounce_classes.length" class="muted">Отказов не было.</p>
        <table v-else>
          <tr v-for="r in stats.data.value.bounce_classes" :key="r.class">
            <td>{{ CLASS[r.class] || r.class }}</td><td>{{ n(r.count) }}</td>
          </tr>
        </table>
      </div>
    </div>
  </template>
</template>

<style scoped>
.chart-wrap { position: relative; }
.chart { width: 100%; height: auto; display: block; }
.chart .s1 { fill: #257de0; }
.chart .s2 { fill: #f47230; }
.chart .hit { fill: transparent; }
.chart .hit:hover { fill: rgba(127, 127, 127, 0.08); }
.grid-lines line { stroke: var(--line, #e5e5e5); stroke-width: 1; }
.chart text { font-size: 11px; fill: var(--muted, #666); }
.legend { display: flex; gap: 14px; color: var(--muted, #666); }
.sw { display: inline-block; width: 10px; height: 10px; border-radius: 2px; margin-right: 5px; vertical-align: -1px; }
.sw.s1 { background: #257de0; }
.sw.s2 { background: #f47230; }
.tip {
  position: absolute; top: 4px; transform: translateX(-50%); pointer-events: none; white-space: nowrap;
  background: var(--card, #fff); border: 1px solid var(--line, #e5e5e5); border-radius: 6px; padding: 6px 8px;
  box-shadow: 0 2px 8px rgba(0, 0, 0, 0.08);
}
.grid.two { grid-template-columns: repeat(auto-fit, minmax(320px, 1fr)); }
</style>
