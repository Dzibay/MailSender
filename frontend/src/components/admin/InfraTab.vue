<script setup>
import { onMounted, reactive } from 'vue'
import { adminApi } from '../../api/admin'
import { useAsync } from '../../composables/useAsync'

const infra = useAsync(() => adminApi.infra())
const action = useAsync((fn) => fn())
const node = reactive({ name: '', api_url: '' })
const ip = reactive({ ip: '', node_id: '', pool: 'transactional', ptr_name: '', status: 'warmup', weight: 100 })

onMounted(infra.run)

async function saveNode() {
  if (await action.run(() => adminApi.saveNode(node))) {
    Object.assign(node, { name: '', api_url: '' })
    infra.run()
  }
}
async function toggleNode(n) {
  if (await action.run(() => adminApi.setNodeEnabled(n.id, !n.enabled))) infra.run()
}
async function saveIp() {
  const payload = { ...ip, node_id: ip.node_id ? Number(ip.node_id) : null, weight: Number(ip.weight) }
  if (await action.run(() => adminApi.saveIp(payload))) {
    Object.assign(ip, { ip: '', ptr_name: '', weight: 100 })
    infra.run()
  }
}
function editIp(row) {
  const n = infra.data.value.nodes.find((x) => x.name === row.node)
  Object.assign(ip, { ip: row.ip, node_id: n?.id ?? '', pool: row.pool, ptr_name: row.ptr_name, status: row.status, weight: row.weight })
}

// ---------- PTR и быстрая пауза IP ----------
const ptr = reactive({})
async function checkPtr(a) {
  const res = await action.run(() => adminApi.checkPtr(a.id))
  if (res) { ptr[a.id] = res; infra.run() }
}
async function setStatus(a, status) {
  if (await action.run(() => adminApi.setIpStatus(a.id, status))) infra.run()
}

// ---------- потолки прогрева (писем в час на провайдера) ----------
const PROV = { default: 'по умолчанию', google: 'Gmail', mailru: 'Mail.ru', yandex: 'Яндекс', outlook: 'Outlook' }
const limitOf = (ipId, p) => infra.data.value.limits.find((l) => (l.ip_id ?? null) === ipId && l.provider === p)?.max_per_hour
const limitEdit = reactive({ ip_id: undefined, values: {} })
function startLimits(ipId) {
  limitEdit.ip_id = ipId
  limitEdit.values = Object.fromEntries(infra.data.value.providers.map((p) => [p, limitOf(ipId, p) ?? '']))
}
async function saveLimits() {
  const ipId = limitEdit.ip_id
  for (const p of infra.data.value.providers) {
    const v = limitEdit.values[p]
    const old = limitOf(ipId, p)
    if (v === '' || v == null) {
      // общий потолок пустым не бывает; свой потолок IP — удаляем, останется общий
      if (ipId != null && old != null && !(await action.run(() => adminApi.setWarmupLimit(ipId, p, null)))) return
    } else if (Number(v) !== old && !(await action.run(() => adminApi.setWarmupLimit(ipId, p, Number(v))))) return
  }
  limitEdit.ip_id = undefined
  infra.run()
}
const ipOverrides = (id) => infra.data.value.limits.filter((l) => l.ip_id === id)

// ---------- внешние SMTP-сервисы ----------
const emptyExt = () => ({ id: null, name: '', title: '', host: '', port: 587, username: '', password: '', daily_limit: 0, priority: 100 })
const ext = reactive(emptyExt())
const extOpen = reactive({ value: false })
const extCheck = reactive({})
function editExt(e) {
  Object.assign(ext, emptyExt(), e ? { ...e, password: '' } : {})
  extOpen.value = true
}
async function saveExt() {
  const payload = { name: ext.name, title: ext.title, host: ext.host, port: Number(ext.port), username: ext.username,
    password: ext.password, daily_limit: Number(ext.daily_limit), priority: Number(ext.priority) }
  if (await action.run(() => adminApi.saveExternal(ext.id, payload))) {
    extOpen.value = false
    infra.run()
  }
}
async function toggleExt(e) {
  if (await action.run(() => adminApi.setExternalEnabled(e.id, !e.enabled))) infra.run()
}
async function checkExt(e) {
  const res = await action.run(() => adminApi.checkExternal(e.id))
  if (res) { extCheck[e.id] = res; infra.run() }
}
async function deleteExt(e) {
  if (!confirm(`Удалить внешний сервис ${e.title || e.name}?`)) return
  if (await action.run(() => adminApi.deleteExternal(e.id))) infra.run()
}

const IP_STATUS = { warmup: 'прогрев', active: 'в работе', paused: 'пауза', retired: 'выведен' }
const fmt = (d) => (d ? new Date(d).toLocaleString('ru-RU') : '—')
// узел «живой», если заходил за настройками в последние 3 минуты
const alive = (n) => n.last_seen_at && Date.now() - new Date(n.last_seen_at).getTime() < 180_000
</script>

<template>
  <p v-if="action.error.value" class="error">{{ action.error.value }}</p>
  <template v-if="infra.data.value">
    <h2>Почтовые узлы</h2>
    <form class="card row wrap" @submit.prevent="saveNode">
      <input v-model="node.name" placeholder="mta1" required pattern="[a-z0-9-]{1,40}" />
      <input v-model="node.api_url" placeholder="https://mta1.pochtar.org:8443" required class="grow" />
      <button class="btn" :disabled="action.loading.value">Сохранить узел</button>
    </form>
    <p v-if="!infra.data.value.nodes.length" class="muted">Узлов нет. Пока их нет, backend отправляет на MTA_API_URL из .env.</p>
    <table v-else>
      <tr><th>Узел</th><th>Адрес</th><th>Связь</th><th>Версия</th><th></th></tr>
      <tr v-for="n in infra.data.value.nodes" :key="n.id" :class="{ off: !n.enabled }">
        <td><b>{{ n.name }}</b></td>
        <td><code>{{ n.api_url }}</code></td>
        <td><span class="badge" :class="alive(n) ? 'delivered' : 'failed'">{{ alive(n) ? 'на связи' : 'нет связи' }}</span>
          <div class="muted small">{{ fmt(n.last_seen_at) }}</div></td>
        <td class="small">{{ n.version || '—' }}</td>
        <td><button class="link" @click="toggleNode(n)">{{ n.enabled ? 'Выключить' : 'Включить' }}</button></td>
      </tr>
    </table>

    <h2>IP-адреса</h2>
    <form class="card row wrap" @submit.prevent="saveIp">
      <input v-model="ip.ip" placeholder="IP" required />
      <select v-model="ip.node_id">
        <option value="">Узел</option>
        <option v-for="n in infra.data.value.nodes" :key="n.id" :value="n.id">{{ n.name }}</option>
      </select>
      <select v-model="ip.pool">
        <option v-for="p in infra.data.value.pools" :key="p.id" :value="p.name">{{ p.name }}</option>
      </select>
      <input v-model="ip.ptr_name" placeholder="PTR: mta1.pochtar.org" />
      <select v-model="ip.status">
        <option v-for="(label, key) in IP_STATUS" :key="key" :value="key">{{ label }}</option>
      </select>
      <label class="inline">вес <input v-model="ip.weight" type="number" min="1" max="1000" class="short" /></label>
      <button class="btn" :disabled="action.loading.value">Сохранить IP</button>
    </form>
    <p v-if="!infra.data.value.ips.length" class="muted">IP нет — письма будут ждать в очереди, пока в пуле не появится адрес.</p>
    <table v-else>
      <tr><th>IP</th><th>PTR</th><th>Узел</th><th>Пул</th><th>Статус</th><th>Вес</th><th>Прогрев с</th><th></th></tr>
      <tr v-for="a in infra.data.value.ips" :key="a.id" :class="{ off: a.status === 'retired' }">
        <td><code>{{ a.ip }}</code></td><td>{{ a.ptr_name || '—' }}</td><td>{{ a.node || '—' }}</td><td>{{ a.pool }}</td>
        <td>{{ IP_STATUS[a.status] }}
          <div v-if="a.ptr_ok === false" class="small danger">PTR не сходится</div>
          <div v-else-if="a.ptr_ok" class="small muted">PTR ок</div>
          <div v-if="ptr[a.id]?.problems?.length" class="small danger">{{ ptr[a.id].problems.join('; ') }}</div>
          <div v-if="ipOverrides(a.id).length" class="small muted">свои потолки/ч:
            {{ ipOverrides(a.id).map((l) => `${PROV[l.provider]} ${l.max_per_hour}`).join(', ') }}</div></td>
        <td>{{ a.weight }}</td>
        <td class="small">{{ a.warmup_started_at ? new Date(a.warmup_started_at).toLocaleDateString('ru-RU') : '—' }}</td>
        <td>
          <button class="link" @click="editIp(a)">Изменить</button>
          <button class="link" @click="checkPtr(a)">Проверить PTR</button>
          <button v-if="a.status === 'paused'" class="link" @click="setStatus(a, 'active')">Включить</button>
          <button v-else-if="a.status !== 'retired'" class="link" @click="setStatus(a, 'paused')">Пауза</button>
          <button class="link" @click="startLimits(a.id)">Потолки</button>
        </td>
      </tr>
    </table>
    <p class="muted small">Пулы: transactional — коды входа и уведомления, bulk — рассылки. Новый IP ставьте в «прогрев» с малым весом.</p>

    <div class="row between">
      <h2>Потолки прогрева</h2>
      <button class="btn ghost" @click="startLimits(null)">Изменить общие</button>
    </div>
    <p class="muted small">Сколько писем в час IP в прогреве отправляет каждому провайдеру. Свой потолок IP действует и после прогрева.</p>
    <table>
      <tr><th v-for="p in infra.data.value.providers" :key="p">{{ PROV[p] }}</th></tr>
      <tr><td v-for="p in infra.data.value.providers" :key="p">{{ limitOf(null, p) ?? '—' }}</td></tr>
    </table>
    <form v-if="limitEdit.ip_id !== undefined" class="card" @submit.prevent="saveLimits">
      <b>{{ limitEdit.ip_id == null ? 'Общие потолки для IP в прогреве' : 'Свои потолки IP ' + infra.data.value.ips.find((a) => a.id === limitEdit.ip_id)?.ip }}</b>
      <div class="row wrap">
        <label v-for="p in infra.data.value.providers" :key="p" class="inline">{{ PROV[p] }}
          <input v-model="limitEdit.values[p]" type="number" min="1" class="short" :placeholder="limitEdit.ip_id == null ? '' : 'общий'" /></label>
      </div>
      <p v-if="limitEdit.ip_id != null" class="muted small">Пустое поле — действует общий потолок.</p>
      <div class="row">
        <button class="btn" :disabled="action.loading.value">Сохранить</button>
        <button type="button" class="link" @click="limitEdit.ip_id = undefined">Отмена</button>
      </div>
    </form>

    <div class="row between">
      <h2>Внешние SMTP-сервисы</h2>
      <button class="btn ghost" @click="editExt(null)">Добавить</button>
    </div>
    <p class="muted small">Запасной выход через чужой SMTP (например, сервис рассылок). Включённый сервис можно выбрать в правилах на вкладке «Выходы».</p>
    <form v-if="extOpen.value" class="card" @submit.prevent="saveExt">
      <div class="row wrap">
        <input v-model="ext.name" placeholder="код: unisender" pattern="[a-z0-9-]{1,30}" :disabled="!!ext.id" required />
        <input v-model="ext.title" placeholder="Название" />
        <input v-model="ext.host" placeholder="smtp.example.com" required class="grow" />
        <label class="inline">порт <input v-model="ext.port" type="number" min="1" max="65535" class="short" /></label>
      </div>
      <div class="row wrap">
        <input v-model="ext.username" placeholder="Логин" autocomplete="off" />
        <input v-model="ext.password" type="password" autocomplete="new-password"
          :placeholder="ext.id ? 'Пароль (пусто — оставить прежний)' : 'Пароль'" />
        <label class="inline">в сутки <input v-model="ext.daily_limit" type="number" min="0" class="short" /></label>
        <label class="inline">приоритет <input v-model="ext.priority" type="number" min="0" max="1000" class="short" /></label>
      </div>
      <p class="muted small">Лимит в сутки 0 — без лимита. Когда лимит исчерпан, выход сам выпадает из правил до завтра.</p>
      <div class="row">
        <button class="btn" :disabled="action.loading.value">Сохранить</button>
        <button type="button" class="link" @click="extOpen.value = false">Отмена</button>
      </div>
    </form>
    <p v-if="!infra.data.value.external.length" class="muted">Внешних сервисов нет.</p>
    <table v-else>
      <tr><th>Сервис</th><th>Сервер</th><th>Лимит/сутки</th><th>Проверка</th><th></th></tr>
      <tr v-for="e in infra.data.value.external" :key="e.id" :class="{ off: !e.enabled }">
        <td><b>{{ e.title || e.name }}</b><div class="muted small"><code>ext-{{ e.name }}</code></div></td>
        <td><code>{{ e.host }}:{{ e.port }}</code><div class="muted small">{{ e.username || 'без логина' }}{{ e.has_password ? ' · пароль сохранён' : '' }}</div></td>
        <td>{{ e.daily_limit || '∞' }}</td>
        <td class="small">
          <span v-if="e.last_check_ok === null" class="muted">не проверялся</span>
          <span v-else class="badge" :class="e.last_check_ok ? 'delivered' : 'failed'">{{ e.last_check_ok ? 'ок' : 'ошибка' }}</span>
          <div class="muted">{{ (extCheck[e.id]?.text || e.last_check_text || '').slice(0, 160) }}</div>
        </td>
        <td>
          <button class="link" @click="checkExt(e)">Проверить</button>
          <button class="link" @click="editExt(e)">Изменить</button>
          <button class="link" @click="toggleExt(e)">{{ e.enabled ? 'Выключить' : 'Включить' }}</button>
          <button v-if="!e.enabled" class="link danger" @click="deleteExt(e)">Удалить</button>
        </td>
      </tr>
    </table>
  </template>
</template>
