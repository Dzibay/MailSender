<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { adminApi } from '../../api/admin'
import { useAsync } from '../../composables/useAsync'
import Icon from '../ui/Icon.vue'

// Интерактивная схема: слева потоки писем, справа выходы (пулы IP и внешние SMTP).
// Связь тянется мышью от точки потока к выходу; на стрелке — доля потока в %. Клик по доле — правка.
// IP-адрес можно перетащить в другой пул. «Запасной» — куда уходят письма, если основной выход отказал.
const props = defineProps({ compact: Boolean })
const emit = defineEmits(['changed', 'add-server', 'add-external'])

const flow = useAsync(() => adminApi.flow())
const action = useAsync((fn) => fn())
const notice = ref('')
onMounted(flow.run)
defineExpose({ reload: flow.run })

const COLORS = { transactional: '#1F5EFF', bulk: '#0F9D8A' }
const num = (n) => Number(n || 0).toLocaleString('ru-RU')
const data = computed(() => flow.data.value)
const exitsByName = computed(() => Object.fromEntries((data.value?.exits || []).map((e) => [e.exit, e])))
const visibleExits = computed(() => (data.value?.exits || []).filter((e) =>
  !props.compact || e.kind === 'ext' || e.ips.length || linked.value.has(e.exit) || spareOf(e.exit).length))
const linked = computed(() => new Set((data.value?.streams || []).flatMap((s) => s.links.map((l) => l.exit))))

const share = (s, l) => {
  const sum = s.links.reduce((a, x) => a + x.weight, 0)
  return sum ? Math.round((l.weight * 100) / sum) : 0
}
const exitTitle = (name) => exitsByName.value[name]?.title || name
const live = (e) => e && (e.kind === 'ext' ? e.status === 'active' : e.ips.some((a) => a.status === 'warmup' || a.status === 'active'))
const STATUS = { active: 'в работе', warmup: 'прогрев', paused: 'пауза', retired: 'выведен' }
const ipClass = (a) => (a.blocks?.length ? 'bad' : a.status === 'active' ? 'ok' : a.status === 'warmup' ? 'warn' : '')

// ---------- геометрия: линии считаем по положению карточек ----------
const board = ref(null)
const geo = reactive({ w: 0, h: 0, ports: {}, targets: {} })
let ro = null
function measure() {
  const el = board.value
  if (!el) return
  const box = el.getBoundingClientRect()
  geo.w = el.scrollWidth
  geo.h = el.scrollHeight
  const ports = {}
  const targets = {}
  el.querySelectorAll('[data-port]').forEach((n) => {
    const r = n.getBoundingClientRect()
    ports[n.dataset.port] = { x: r.left - box.left + r.width / 2, y: r.top - box.top + r.height / 2 }
  })
  el.querySelectorAll('[data-target]').forEach((n) => {
    const r = n.getBoundingClientRect()
    targets[n.dataset.target] = { x: r.left - box.left, y: r.top - box.top + Math.min(r.height / 2, 34) }
  })
  geo.ports = ports
  geo.targets = targets
}
onMounted(() => {
  ro = new ResizeObserver(() => measure())
  window.addEventListener('resize', measure)
})
onBeforeUnmount(() => { ro?.disconnect(); window.removeEventListener('resize', measure); stopDrag() })
watch(() => flow.data.value, async () => {
  await nextTick()
  if (board.value && ro) { ro.disconnect(); ro.observe(board.value); board.value.querySelectorAll('.node').forEach((n) => ro.observe(n)) }
  measure()
})

const curve = (a, b) => {
  const dx = Math.max(60, (b.x - a.x) / 2)
  return `M${a.x},${a.y} C${a.x + dx},${a.y} ${b.x - dx},${b.y} ${b.x},${b.y}`
}
const mid = (a, b) => ({ x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 })
const edges = computed(() => {
  const out = []
  for (const s of data.value?.streams || []) {
    const a = geo.ports[s.key]
    for (const l of s.links) {
      const b = geo.targets[l.exit]
      if (!a || !b) continue
      const p = share(s, l)
      out.push({ id: `${s.key}>${l.exit}`, stream: s, link: l, d: curve(a, b), m: mid(a, b), pct: p,
                 color: COLORS[s.stream], width: 2 + (p / 100) * 6, dead: !live(exitsByName.value[l.exit]) })
    }
  }
  // подписи, оказавшиеся рядом, разводим по вертикали
  const sorted = [...out].sort((x, y) => x.m.y - y.m.y)
  for (let i = 1; i < sorted.length; i++) {
    if (Math.abs(sorted[i].m.x - sorted[i - 1].m.x) < 70 && sorted[i].m.y - sorted[i - 1].m.y < 28) {
      sorted[i].m = { ...sorted[i].m, y: sorted[i - 1].m.y + 28 }
    }
  }
  return out
})

// ---------- протягивание связи ----------
const drag = reactive({ on: false, stream: null, from: null, to: null, over: '' })
function startDrag(stream, ev) {
  if (ev.button !== undefined && ev.button !== 0) return
  ev.preventDefault()
  measure()
  drag.on = true
  drag.stream = stream
  drag.from = geo.ports[stream.key]
  drag.to = { ...drag.from }
  window.addEventListener('pointermove', onMove)
  window.addEventListener('pointerup', onUp)
}
function onMove(ev) {
  const box = board.value.getBoundingClientRect()
  drag.to = { x: ev.clientX - box.left, y: ev.clientY - box.top }
  const el = document.elementFromPoint(ev.clientX, ev.clientY)?.closest('[data-target]')
  drag.over = el ? el.dataset.target : ''
}
function onUp() {
  const target = drag.over
  const stream = drag.stream
  stopDrag()
  if (target && stream) connect(stream, target)
}
function stopDrag() {
  drag.on = false
  drag.over = ''
  window.removeEventListener('pointermove', onMove)
  window.removeEventListener('pointerup', onUp)
}

// доли храним как веса с суммой 100: новая связь получает равную долю, остальные ужимаются пропорционально
function normalize(links) {
  const sum = links.reduce((a, x) => a + x.weight, 0) || 1
  const out = links.map((x) => ({ exit: x.exit, weight: Math.round((x.weight * 100) / sum) }))
  const diff = 100 - out.reduce((a, x) => a + x.weight, 0)
  if (out.length) out[0].weight = Math.max(0, out[0].weight + diff)
  return out
}
function withShare(links, exit, pct) {
  const others = links.filter((x) => x.exit !== exit)
  const rest = others.reduce((a, x) => a + x.weight, 0)
  const scaled = others.map((x) => ({ exit: x.exit, weight: rest ? (x.weight * (100 - pct)) / rest : (100 - pct) / others.length }))
  return normalize([...scaled, { exit, weight: pct }].filter((x) => x.weight > 0 || x.exit === exit))
}

async function save(stream, links, text) {
  const dead = links.filter((l) => l.weight > 0 && !live(exitsByName.value[l.exit]))
  if (dead.length && !confirm(`Выход «${dead.map((l) => exitTitle(l.exit)).join('», «')}» сейчас не работает `
      + '(нет IP в работе или он выключен). Письма туда будут уходить на запасной выход. Сохранить?')) return false
  if (await action.run(() => adminApi.saveFlow(stream.key, links))) {
    notice.value = text
    await flow.run()
    emit('changed')
    return true
  }
  return false
}
function connect(stream, exit) {
  if (exitsByName.value[exit]?.kind === 'own') {
    notice.value = 'Личный сервер работает только на своего клиента — общий поток туда не направить.'
    return
  }
  if (stream.links.some((l) => l.exit === exit)) { openEdit(stream, exit); return }
  const pct = Math.round(100 / (stream.links.length + 1))
  const links = withShare(stream.implicit ? stream.links : stream.links, exit, pct)
  save(stream, links, `${stream.title}: добавлен выход «${exitTitle(exit)}» — ${pct}%.`)
}

// ---------- правка доли ----------
const edit = reactive({ stream: null, exit: '', pct: 0, x: 0, y: 0 })
function openEdit(stream, exit) {
  const l = stream.links.find((x) => x.exit === exit)
  const e = edges.value.find((x) => x.id === `${stream.key}>${exit}`)
  Object.assign(edit, { stream, exit, pct: l ? share(stream, l) : 0, x: e?.m.x || 200, y: e?.m.y || 100 })
}
async function applyEdit() {
  const s = edit.stream
  const pct = Math.min(100, Math.max(0, Number(edit.pct) || 0))
  if (await save(s, withShare(s.links, edit.exit, pct), `${s.title} → «${exitTitle(edit.exit)}»: ${pct}%.`)) edit.stream = null
}
async function removeEdit() {
  const s = edit.stream
  const left = s.links.filter((x) => x.exit !== edit.exit)
  if (!left.length) { action.error.value = 'У потока должен остаться хотя бы один выход.'; return }
  if (await save(s, normalize(left), `${s.title}: выход «${exitTitle(edit.exit)}» убран, его доля разделена между остальными.`)) edit.stream = null
}

// ---------- запасной выход: свой у каждого потока ----------
const STREAM_TITLES = { transactional: 'транзакционных', bulk: 'массовых' }
const spareOf = (exit) => Object.entries(data.value?.failover || {}).filter(([, v]) => v === exit).map(([k]) => k)
async function setFailover(stream, exit) {
  if (await action.run(() => adminApi.setFailover(stream, exit))) {
    notice.value = exit ? `Запасной выход ${STREAM_TITLES[stream]} — «${exitTitle(exit)}».`
      : `Запасной выход ${STREAM_TITLES[stream]} выключен.`
    flow.run()
  }
}

// ---------- перенос IP между пулами ----------
const dragIp = ref(null)
const dropOver = ref('')
function ipDragStart(a, ev) { dragIp.value = a; ev.dataTransfer.effectAllowed = 'move'; ev.dataTransfer.setData('text/plain', a.ip) }
async function ipDrop(pool) {
  const a = dragIp.value
  dragIp.value = null
  dropOver.value = ''
  if (!a || a.pool === pool) return
  if (await action.run(() => adminApi.setIpPool(a.id, pool))) {
    notice.value = `${a.ip} перенесён в «${exitTitle(pool)}».`
    flow.run()
    emit('changed')
  }
}
</script>

<template>
  <div class="flow">
    <p v-if="flow.error.value" class="error">{{ flow.error.value }}</p>
    <div v-if="data" class="flow-bar row wrap">
      <span class="muted small"><Icon name="route" :size="15" /> Тяните от точки <span class="port-mini"></span> потока к выходу, чтобы направить туда часть писем. Нажмите на долю, чтобы изменить.</span>
      <span class="grow"></span>
      <label v-for="(t, k) in STREAM_TITLES" :key="k" class="inline small">Запасной {{ t }}
        <select :value="data.failover?.[k] || ''" @change="setFailover(k, $event.target.value)">
          <option value="">нет</option>
          <option v-for="e in data.exits.filter((x) => x.kind !== 'own')" :key="e.exit" :value="e.exit">{{ e.title }}</option>
        </select>
      </label>
    </div>
    <p v-if="action.error.value" class="error">{{ action.error.value }}</p>
    <p v-if="notice" class="flow-notice small">{{ notice }}</p>

    <div v-if="data" class="board-wrap">
      <div ref="board" class="board" :class="{ dragging: drag.on }">
        <svg class="wires">
          <path v-for="e in edges" :key="e.id" :d="e.d" :stroke="e.color" :stroke-width="e.width" fill="none"
                :stroke-dasharray="e.dead ? '6 6' : null" :opacity="e.dead ? .55 : .85" stroke-linecap="round" />
          <path v-if="drag.on && drag.from" :d="curve(drag.from, drag.to)" :stroke="COLORS[drag.stream.stream]" stroke-width="3"
                stroke-dasharray="5 5" fill="none" />
        </svg>

        <div class="col streams">
          <div class="col-title">Потоки писем</div>
          <div v-for="s in data.streams" :key="s.key" class="node stream" :class="{ start: s.tier === 'start' }"
               :style="{ '--c': COLORS[s.stream] }">
            <div class="row between"><b>{{ s.title }}</b><span class="muted small">{{ num(s.per_hour) }}/ч</span></div>
            <div class="muted small">{{ s.tier === 'start' ? 'новые и сомнительные клиенты' : 'проверенные клиенты' }} ·
              {{ s.stream === 'transactional' ? 'коды, чеки, уведомления' : 'рассылки и новости' }}</div>
            <div class="small counts">
              <span :title="`Клиентов на уровне; писали за неделю — ${s.senders}`">клиентов <b>{{ num(s.clients) }}</b></span>
              <span>сегодня <b>{{ num(s.today) }}</b></span>
              <span>за неделю <b>{{ num(s.week) }}</b></span>
            </div>
            <div v-if="s.implicit" class="small hint">по умолчанию — {{ s.tier === 'start' ? 'в стартовый пул потока' : 'весь поток в свой пул' }}</div>
            <span class="port" :data-port="s.key" title="Потяните к выходу" @pointerdown="startDrag(s, $event)"></span>
          </div>
          <p v-if="data.precise_rules" class="small muted rules-note">
            + {{ data.precise_rules }} точн. правил (по почтовому сервису или клиенту) — во вкладке «Правила и блоки».
          </p>
        </div>

        <div class="col exits">
          <div class="col-title">Выходы</div>
          <div v-for="e in visibleExits" :key="e.exit" class="node exit" :data-target="e.exit"
               :class="{ over: drag.over === e.exit || dropOver === e.exit, empty: !live(e), ext: e.kind === 'ext', own: e.kind === 'own' }"
               @dragover.prevent="e.kind === 'pool' && (dropOver = e.exit)" @dragleave="dropOver = ''"
               @drop.prevent="e.kind === 'pool' && ipDrop(e.exit)">
            <div class="row between">
              <b><Icon :name="e.kind === 'ext' ? 'external' : 'server'" :size="16" /> {{ e.title }}</b>
              <span class="row" style="gap: 6px">
                <span v-if="spareOf(e.exit).length" class="badge warn">запасной {{ spareOf(e.exit).map((k) => STREAM_TITLES[k]).join(', ') }}</span>
                <span v-if="e.blocks.length" class="badge bad">блок: {{ e.blocks.map((b) => b.provider).join(', ') }}</span>
                <span class="muted small">{{ e.hour }}/ч</span>
              </span>
            </div>
            <div v-if="e.kind === 'own'" class="small muted">
              только письма клиента · сервер {{ e.nodes.join(', ') }} ·
              {{ e.fallback === 'shared' ? 'если недоступен — по общей схеме' : 'если недоступен — письма ждут' }}
            </div>
            <template v-if="e.kind === 'pool' || e.kind === 'own'">
              <div v-if="e.ips.length" class="chips">
                <span v-for="a in e.ips" :key="a.id" class="chip" :class="ipClass(a)" :draggable="e.kind === 'pool'"
                      :title="`${a.ip} · ${a.node || 'без узла'} · ${STATUS[a.status] || a.status}${a.warm_day ? ', день ' + a.warm_day : ''}${a.ptr_ok === false ? ' · PTR не настроен' : ''}${e.kind === 'pool' ? '. Перетащите в другой пул.' : ''}`"
                      @dragstart="ipDragStart(a, $event)" @dragend="dropOver = ''">
                  <span class="dot" :class="ipClass(a)"></span>{{ a.ip }}
                  <small v-if="a.status === 'warmup'">д{{ a.warm_day }}</small>
                  <small v-else-if="a.status === 'paused'">пауза</small>
                </span>
              </div>
              <div v-else class="small muted">{{ e.kind === 'own' ? 'У сервера нет рабочих IP — письма клиента ждут.' : 'IP нет — перетащите сюда IP или добавьте сервер.' }}</div>
            </template>
            <div v-else class="small muted">
              {{ e.host }} · {{ e.status === 'active' ? 'включён' : 'выключен' }}
              <template v-if="e.daily_limit"> · до {{ e.daily_limit }}/сут</template>
              <template v-if="e.check_ok === false"> · <span class="danger">проверка не прошла</span></template>
            </div>
          </div>
          <div class="row add-row">
            <button class="btn ghost sm" @click="emit('add-server')"><Icon name="plus" :size="15" /> Сервер</button>
            <button class="btn ghost sm" @click="emit('add-external')"><Icon name="plus" :size="15" /> Внешний SMTP</button>
          </div>
        </div>

        <button v-for="e in edges" :key="'l' + e.id" class="share" :style="{ left: e.m.x + 'px', top: e.m.y + 'px', '--c': e.color }"
                :title="`${e.stream.title} → ${exitTitle(e.link.exit)}: ${e.pct}%. Нажмите, чтобы изменить`"
                @click="openEdit(e.stream, e.link.exit)">{{ e.pct }}%</button>

        <div v-if="edit.stream" class="pop card" :class="{ up: edit.y > geo.h / 2 }"
             :style="{ left: Math.min(Math.max(edit.x, 160), geo.w - 160) + 'px', top: (edit.y > geo.h / 2 ? edit.y - 18 : edit.y + 18) + 'px' }">
          <div class="row between"><b class="small">{{ edit.stream.title }} → {{ exitTitle(edit.exit) }}</b>
            <button class="link" aria-label="Закрыть" @click="edit.stream = null"><Icon name="x" :size="16" /></button></div>
          <label>Доля потока, %
            <div class="row"><input v-model.number="edit.pct" type="range" min="0" max="100" class="grow" />
              <input v-model.number="edit.pct" type="number" min="0" max="100" class="short" /></div>
          </label>
          <p class="muted small">Остальные выходы потока поделят оставшиеся {{ 100 - (Number(edit.pct) || 0) }}% в прежней пропорции.</p>
          <div class="row">
            <button class="btn sm" :disabled="action.loading.value" @click="applyEdit">Сохранить</button>
            <button class="btn ghost danger sm" :disabled="action.loading.value" @click="removeEdit">Убрать связь</button>
          </div>
        </div>
      </div>
    </div>
    <div v-if="data" class="legend small muted row wrap">
      <span><i class="sw" :style="{ background: COLORS.transactional }"></i>Транзакционные</span>
      <span><i class="sw" :style="{ background: COLORS.bulk }"></i>Массовые</span>
      <span>штриховая полоса — стартовые клиенты</span>
      <span><span class="dot ok"></span> в работе</span>
      <span><span class="dot warn"></span> прогрев</span>
      <span><span class="dot"></span> пауза</span>
      <span><span class="dot bad"></span> блок</span>
      <span>пунктир — выход сейчас не работает</span>
    </div>
  </div>
</template>

<style scoped>
.flow-bar { margin-bottom: 10px; }
.flow-bar select { padding: 5px 8px; }
.flow-notice { background: var(--ok-soft); color: var(--ok); border-radius: 8px; padding: 6px 12px; display: inline-block; }
.port-mini { display: inline-block; width: 10px; height: 10px; border-radius: 50%; border: 2px solid var(--accent); vertical-align: middle; }
.board-wrap { overflow-x: auto; background: var(--surface-2); border: 1px solid var(--border); border-radius: var(--radius);
  background-image: radial-gradient(#d5def0 1px, transparent 1px); background-size: 18px 18px; }
.board { position: relative; display: grid; grid-template-columns: 240px minmax(140px, 1fr) minmax(320px, 1.6fr); min-width: 760px; padding: 18px 20px 20px; gap: 0; }
.board.dragging { cursor: grabbing; user-select: none; }
.wires { position: absolute; left: 0; top: 0; width: 100%; height: 100%; pointer-events: none; overflow: visible; }
.col { display: flex; flex-direction: column; gap: 14px; position: relative; z-index: 1; }
.streams { grid-column: 1; justify-content: center; }
.exits { grid-column: 3; }
.col-title { font-size: 11px; font-weight: 650; text-transform: uppercase; letter-spacing: .06em; color: #8a96b0; }
.node { background: var(--surface); border: 1px solid var(--border); border-radius: 12px; padding: 12px 14px; box-shadow: var(--shadow); position: relative; }
.stream { border-left: 4px solid var(--c); padding-right: 22px; }
.stream .hint { color: var(--warn); margin-top: 4px; }
.stream.start { border-left-style: dashed; }
.stream .counts { display: flex; flex-wrap: wrap; gap: 4px 12px; margin-top: 4px; color: var(--muted); }
.stream .counts b { color: var(--text); font-weight: 600; }
.port { position: absolute; right: -9px; top: 50%; width: 18px; height: 18px; margin-top: -9px; border-radius: 50%;
  background: var(--surface); border: 3px solid var(--c); cursor: crosshair; touch-action: none; transition: transform .12s; }
.port:hover { transform: scale(1.25); }
.exit { border-left: 4px solid var(--accent); transition: border-color .12s, box-shadow .12s; }
.exit.ext { border-left-color: #7c8db5; }
.exit.own { border-left-color: #8b5cf6; }
.exit.empty { border-left-color: var(--border-strong); background: #fbfcff; }
.exit.over { border-color: var(--accent); box-shadow: 0 0 0 3px color-mix(in srgb, var(--accent) 25%, transparent); }
.exit b { display: inline-flex; align-items: center; gap: 6px; }
.chips { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 8px; }
.chip { display: inline-flex; align-items: center; gap: 6px; font: 12px var(--mono); background: var(--surface-2); border: 1px solid var(--border);
  border-radius: 99px; padding: 3px 10px 3px 8px; cursor: grab; }
.chip small { font-family: var(--font); color: var(--muted); }
.chip.bad { border-color: #f4b7bb; background: var(--danger-soft); }
.add-row { gap: 8px; }
.share { position: absolute; z-index: 2; transform: translate(-50%, -50%); font: 600 12px var(--font); color: var(--text);
  background: var(--surface); border: 2px solid var(--c); border-radius: 99px; padding: 2px 9px; cursor: pointer; box-shadow: var(--shadow); }
.share:hover { background: var(--accent-soft); }
.pop { position: absolute; z-index: 5; width: 300px; transform: translateX(-50%); box-shadow: var(--shadow-lg); }
.pop.up { transform: translate(-50%, -100%); }
.pop label { margin: 10px 0 0; }
.pop .grow { min-width: 0; padding: 0; }
.pop .short { width: 70px; }
.rules-note { margin: 0; }
.legend { gap: 16px; margin-top: 10px; }
.legend .sw { display: inline-block; width: 14px; height: 4px; border-radius: 2px; vertical-align: middle; margin-right: 6px; }
</style>
