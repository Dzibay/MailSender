<script setup>
import { computed, onMounted, reactive, ref } from 'vue'
import { adminApi } from '../../api/admin'
import { useAsync } from '../../composables/useAsync'

// Страница «Выходы»: через что уходят письма и правила распределения потоков.
const data = useAsync(() => adminApi.exits())
const domains = useAsync(() => adminApi.domains())
const action = useAsync((fn) => fn())
const notice = ref('')
onMounted(() => { data.run(); domains.run() })

const STREAMS = { '*': 'все потоки', transactional: 'транзакционный', bulk: 'массовый' }
const PROVIDERS = { '*': 'все провайдеры', google: 'Gmail', mailru: 'Mail.ru', yandex: 'Яндекс', outlook: 'Outlook', other: 'остальные' }
const STATUS = { active: 'работает', warmup: 'прогрев', paused: 'пауза', empty: 'нет IP', retired: 'выведен' }
const KIND = { pool: 'Пулы потоков', ip: 'Наши IP', ext: 'Внешние сервисы' }
const badge = (s) => ({ active: 'delivered', warmup: 'deferred', paused: 'failed', empty: 'failed' })[s] || ''

const exits = computed(() => data.data.value?.exits || [])
const byKind = (kind) => exits.value.filter((x) => x.kind === kind)
const exitTitle = (name) => exits.value.find((x) => x.exit === name)?.title || name

// ---------- выключить / включить выход ----------
async function toggle(x) {
  if (x.kind === 'ip') {
    const next = x.status === 'paused' ? 'active' : 'paused'
    if (next === 'paused' && !confirm(`Поставить ${x.title} на паузу? Его трафик уйдёт на остальные IP пула.`)) return
    if (await action.run(() => adminApi.setIpStatus(x.id, next))) data.run()
  } else if (x.kind === 'ext') {
    if (await action.run(() => adminApi.setExternalEnabled(x.id, x.status !== 'active'))) data.run()
  }
}

// ---------- проверка выхода тестовым письмом ----------
const test = reactive({ exit: '', domain_id: '', to: '' })
async function sendTest() {
  const res = await action.run(() => adminApi.testExit(test.exit, Number(test.domain_id), test.to))
  if (res) notice.value = `Письмо ${res.id} отправлено через ${test.exit}. Статус и ответ сервера — во вкладке «Письма».`
}
const okDomains = computed(() => (domains.data.value || []).filter((d) => d.status === 'verified'))

// ---------- правила ----------
const empty = () => ({ id: null, stream: 'bulk', provider: '*', org_id: '', exits: [{ exit: 'bulk', weight: 100 }], enabled: true, note: '' })
const form = reactive(empty())
const editing = ref(false)
function edit(rule) {
  Object.assign(form, empty(), rule ? { ...rule, org_id: rule.org_id || '', exits: rule.exits.map((e) => ({ ...e })) } : {})
  editing.value = true
}
function addExit() {
  const used = new Set(form.exits.map((e) => e.exit))
  const free = exits.value.find((x) => !used.has(x.exit))
  if (free) form.exits.push({ exit: free.exit, weight: 0 })
}
const total = computed(() => form.exits.reduce((s, e) => s + Number(e.weight || 0), 0))
const share = (w) => (total.value ? Math.round((Number(w || 0) * 100) / total.value) : 0)

// прикидка: сколько писем в час пойдёт через выход (средний поток за сутки × доля)
const ratePerHour = computed(() => {
  const rows = data.data.value?.rate || []
  return rows.filter((r) => (form.stream === '*' || r.stream === form.stream) && (form.provider === '*' || r.provider === form.provider))
    .reduce((s, r) => s + r.per_hour, 0)
})
function preview(e) {
  const expected = Math.round((ratePerHour.value * share(e.weight)) / 100)
  const x = exits.value.find((v) => v.exit === e.exit)
  let cap = null
  if (x?.kind === 'ip' && x.limits) {
    cap = form.provider !== '*' && form.provider !== 'other' ? x.limits[form.provider] ?? x.limits.default : x.limits.default
  } else if (x?.kind === 'ext' && x.daily_limit) {
    cap = Math.floor(x.daily_limit / 24)
  }
  return { expected, cap, over: cap != null && expected > cap }
}

async function saveRule() {
  const payload = { ...form, org_id: form.org_id ? Number(form.org_id) : null, exits: form.exits.map((e) => ({ exit: e.exit, weight: Number(e.weight) })) }
  if (await action.run(() => adminApi.saveRule(form.id, payload))) {
    editing.value = false
    notice.value = 'Правило сохранено. Почтовые узлы применят его в течение минуты.'
    data.run()
  }
}
async function removeRule(rule) {
  if (!confirm('Удалить правило?')) return
  if (await action.run(() => adminApi.deleteRule(rule.id))) data.run()
}
async function toggleRule(rule) {
  if (await action.run(() => adminApi.saveRule(rule.id, { ...rule, enabled: !rule.enabled }))) data.run()
}
// ---------- блоки и тормоза (умная отправка) ----------
const blocks = computed(() => data.data.value?.blocks || [])
const blockForm = reactive({ exit: '', provider: '*', kind: 'block', max_per_hour: 100, hours: 6, reason: '' })
const fmt = (d) => (d ? new Date(d).toLocaleString('ru-RU') : '—')
async function addBlock() {
  const body = { ...blockForm, hours: Number(blockForm.hours), max_per_hour: blockForm.kind === 'throttle' ? Number(blockForm.max_per_hour) : null }
  if (await action.run(() => adminApi.addBlock(body))) {
    notice.value = 'Сохранено. Узлы применят в течение минуты.'
    blockForm.exit = ''
    data.run()
  }
}
async function liftBlock(b) {
  if (await action.run(() => adminApi.liftBlock(b.id))) data.run()
}

const pct = (p) => {
  const sent = p.delivered + p.bounced
  return sent ? `${Math.round((p.bounced * 100) / sent)}%` : '—'
}
</script>

<template>
  <section>
    <p v-if="notice" class="notice">{{ notice }}</p>
    <p v-if="action.error.value || data.error.value" class="error">{{ action.error.value || data.error.value }}</p>

    <template v-if="data.data.value">
      <template v-for="(label, kind) in KIND" :key="kind">
        <h2>{{ label }}</h2>
        <p v-if="!byKind(kind).length" class="muted">
          {{ kind === 'ext' ? 'Внешних сервисов нет — заводятся во вкладке «Серверы и IP».' : 'Нет.' }}
        </p>
        <table v-else>
          <tr><th>Выход</th><th>Статус</th><th>За час</th><th>За сутки</th><th>Отказы за сутки по провайдерам</th><th></th></tr>
          <tr v-for="x in byKind(kind)" :key="x.exit" :class="{ off: x.status === 'paused' }">
            <td><b>{{ x.title }}</b><div class="muted small"><code>{{ x.exit }}</code>
              <template v-if="x.kind === 'ip'"> · {{ x.pool }} · {{ x.node || 'без узла' }}</template>
              <template v-if="x.kind === 'pool' && x.members.length"> · {{ x.members.length }} IP</template></div></td>
            <td><span class="badge" :class="badge(x.status)">{{ STATUS[x.status] || x.status }}</span>
              <div v-if="x.kind === 'ip' && x.ptr_ok === false" class="small danger">PTR не сходится</div>
              <div v-if="x.kind === 'ext' && x.left_today != null" class="small muted">осталось сегодня {{ x.left_today }}</div>
              <div v-if="x.kind === 'ext' && x.last_check_ok === false" class="small danger" :title="x.last_check_text">проверка не прошла</div></td>
            <td>{{ x.hour }}</td>
            <td>{{ x.day }}</td>
            <td class="small">
              <div v-for="(p, prov) in x.providers" :key="prov" :title="p.last_response || ''">
                {{ PROVIDERS[prov] || prov }}: {{ pct(p) }} <span class="muted">({{ p.delivered }}✓ {{ p.bounced }}✗ {{ p.deferred }}⏳)</span>
              </div>
              <span v-if="!Object.keys(x.providers).length" class="muted">—</span>
              <div v-if="x.limits && Object.keys(x.limits).length" class="muted">потолок/ч:
                {{ Object.entries(x.limits).map(([p, v]) => `${PROVIDERS[p] || 'прочие'} ${v}`).join(', ') }}</div>
            </td>
            <td>
              <button v-if="x.kind !== 'pool'" class="link" @click="toggle(x)">{{ x.status === 'paused' ? 'Включить' : 'Выключить' }}</button>
              <button class="link" @click="test.exit = x.exit">Проверить</button>
            </td>
          </tr>
        </table>
      </template>

      <form v-if="test.exit" class="card row wrap" @submit.prevent="sendTest">
        <b>Проверить {{ exitTitle(test.exit) }}:</b>
        <select v-model="test.domain_id" required>
          <option value="">Домен отправителя</option>
          <option v-for="d in okDomains" :key="d.id" :value="d.id">{{ d.domain }} ({{ d.org_name }})</option>
        </select>
        <input v-model="test.to" type="email" placeholder="Тестовый ящик" required />
        <button class="btn" :disabled="action.loading.value">Отправить</button>
        <button type="button" class="link" @click="test.exit = ''">Отмена</button>
      </form>

      <h2>Блоки и тормоза</h2>
      <p class="muted small">Ставятся сами: провайдер ответил «блок / спам / репутация» — выход снимается у этого провайдера
        на несколько часов, письма идут через остальные IP или запасной выход; ответы «слишком быстро» — потолок писем в час.
        Снимаются сами по сроку. Пороги — во вкладке «Настройки».</p>
      <table v-if="blocks.length">
        <tr><th>Выход</th><th>Провайдер</th><th>Что</th><th>Почему</th><th>До</th><th></th></tr>
        <tr v-for="b in blocks" :key="b.id">
          <td>{{ exitTitle(b.exit) }}<div class="muted small"><code>{{ b.exit }}</code></div></td>
          <td>{{ PROVIDERS[b.provider] || b.provider }}</td>
          <td><span class="badge" :class="b.kind === 'block' ? 'failed' : 'deferred'">{{ b.kind === 'block' ? 'снят' : `≤ ${b.max_per_hour}/ч` }}</span>
            <div class="muted small">{{ b.auto ? 'автоматически' : 'вручную' }}</div></td>
          <td class="small">{{ b.reason }}<div v-if="b.response" class="muted">{{ b.response }}</div></td>
          <td>{{ fmt(b.until) }}</td>
          <td><button class="link" @click="liftBlock(b)">Снять</button></td>
        </tr>
      </table>
      <p v-else class="muted">Сейчас все выходы работают без ограничений.</p>
      <form class="card row wrap" @submit.prevent="addBlock">
        <select v-model="blockForm.exit" required>
          <option value="">Выход</option>
          <option v-for="x in exits" :key="x.exit" :value="x.exit">{{ x.title }} ({{ x.exit }})</option>
        </select>
        <select v-model="blockForm.provider"><option v-for="(l, k) in PROVIDERS" :key="k" :value="k">{{ l }}</option></select>
        <select v-model="blockForm.kind"><option value="block">снять</option><option value="throttle">потолок</option></select>
        <input v-if="blockForm.kind === 'throttle'" v-model.number="blockForm.max_per_hour" type="number" min="1" class="short" title="писем в час" />
        <label class="inline">на <input v-model.number="blockForm.hours" type="number" min="0.1" step="0.5" class="short" /> ч</label>
        <input v-model="blockForm.reason" placeholder="Причина" class="grow" />
        <button class="btn ghost" :disabled="action.loading.value">Добавить</button>
      </form>

      <div class="row between">
        <h2>Правила распределения</h2>
        <button class="btn ghost" @click="edit(null)">Новое правило</button>
      </div>
      <p class="muted small">Подходит самое точное правило: сначала по клиенту, потом по провайдеру, потом по потоку.
        Если правил нет или все выходы правила выключены — письмо идёт в пул своего потока.
        Выключенный выход сам исключается, его доля делится между остальными.</p>
      <table v-if="data.data.value.rules.length">
        <tr><th>Поток</th><th>Провайдер</th><th>Клиент</th><th>Выходы</th><th></th></tr>
        <tr v-for="r in data.data.value.rules" :key="r.id" :class="{ off: !r.enabled }">
          <td>{{ STREAMS[r.stream] }}</td><td>{{ PROVIDERS[r.provider] || r.provider }}</td>
          <td>{{ r.org_name || (r.trust === 'start' ? 'стартовые' : 'все') }}</td>
          <td>
            <span v-for="e in r.exits" :key="e.exit" class="badge">{{ exitTitle(e.exit) }} — {{
              Math.round((e.weight * 100) / (r.exits.reduce((s, v) => s + v.weight, 0) || 1)) }}%</span>
            <div v-if="r.note" class="muted small">{{ r.note }}</div>
          </td>
          <td>
            <button class="link" @click="edit(r)">Изменить</button>
            <button class="link" @click="toggleRule(r)">{{ r.enabled ? 'Выключить' : 'Включить' }}</button>
            <button class="link danger" @click="removeRule(r)">Удалить</button>
          </td>
        </tr>
      </table>
      <p v-else class="muted">Правил нет: транзакционные письма идут через пул transactional, массовые — через bulk.</p>

      <form v-if="editing" class="card" @submit.prevent="saveRule">
        <h2>{{ form.id ? 'Правило #' + form.id : 'Новое правило' }}</h2>
        <div class="row wrap">
          <select v-model="form.stream"><option v-for="(l, k) in STREAMS" :key="k" :value="k">{{ l }}</option></select>
          <select v-model="form.provider"><option v-for="(l, k) in PROVIDERS" :key="k" :value="k">{{ l }}</option></select>
          <select v-model="form.org_id">
            <option value="">все клиенты</option>
            <option v-for="o in data.data.value.orgs" :key="o.id" :value="o.id">{{ o.name }}</option>
          </select>
          <label class="inline"><input v-model="form.enabled" type="checkbox" /> включено</label>
        </div>
        <table>
          <tr><th>Выход</th><th>Вес</th><th>Доля</th><th>Ожидается в час</th><th></th></tr>
          <tr v-for="(e, i) in form.exits" :key="i">
            <td><select v-model="e.exit">
              <option v-for="x in exits" :key="x.exit" :value="x.exit">{{ x.title }} ({{ x.exit }})</option>
            </select></td>
            <td class="row"><input v-model.number="e.weight" type="range" min="0" max="100" />
              <input v-model.number="e.weight" type="number" min="0" max="1000" class="short" /></td>
            <td>{{ share(e.weight) }}%</td>
            <td :class="{ danger: preview(e).over }">≈ {{ preview(e).expected }}
              <span v-if="preview(e).cap != null" class="muted small"> / потолок {{ preview(e).cap }}</span>
              <div v-if="preview(e).over" class="small">выше потолка — письма будут копиться в очереди</div></td>
            <td><button v-if="form.exits.length > 1" type="button" class="link" @click="form.exits.splice(i, 1)">убрать</button></td>
          </tr>
        </table>
        <p class="muted small">Прикидка по среднему потоку за последние сутки: ≈ {{ Math.round(ratePerHour) }} писем в час под это правило.</p>
        <div class="row wrap">
          <button type="button" class="btn ghost" @click="addExit">Добавить выход</button>
          <input v-model="form.note" placeholder="Заметка" class="grow" />
          <button class="btn" :disabled="action.loading.value || !total">Сохранить</button>
          <button type="button" class="link" @click="editing = false">Отмена</button>
        </div>
      </form>
    </template>
  </section>
</template>
