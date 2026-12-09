<script setup>
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { adminApi } from '../../api/admin'
import { useAsync } from '../../composables/useAsync'
import FlowDiagram from './FlowDiagram.vue'
import Icon from '../ui/Icon.vue'

// «Серверы и потоки»: схема потоков, свои серверы (ставим сами по SSH), внешние SMTP.
const emit = defineEmits(['go'])
const page = useAsync(() => adminApi.servers())
const action = useAsync((fn) => fn())
const notice = ref('')
const diagram = ref(null)
onMounted(page.run)

const d = computed(() => page.data.value)
const POOLS = {
  transactional: 'Основной · транзакционный', bulk: 'Основной · массовый',
  'start-transactional': 'Стартовый · транзакционный', 'start-bulk': 'Стартовый · массовый',
  'spare-transactional': 'Запасной · транзакционный', 'spare-bulk': 'Запасной · массовый',
}
const STATUS = { queued: 'в очереди', running: 'ставим', done: 'готово', failed: 'ошибка' }
const IP_STATUS = { warmup: 'прогрев', active: 'в работе', paused: 'пауза' }
const alive = (n) => n.last_seen_at && Date.now() - new Date(n.last_seen_at).getTime() < 180_000
const fmt = (t) => (t ? new Date(t).toLocaleString('ru-RU') : '—')
const nodeIps = (n) => (d.value?.ips || []).filter((a) => a.node_id === n.id)
const installOf = (n) => (d.value?.installs || []).find((i) => i.node_id === n.id)
const stepIndex = (i) => Math.max(0, (d.value?.steps || []).findIndex((s) => s[0] === i.step))
const stepTitle = (i) => (d.value?.steps || []).find((s) => s[0] === i.step)?.[1] || i.step || 'ожидание'
const busy = computed(() => (d.value?.installs || []).some((i) => i.status === 'queued' || i.status === 'running'))
// установки, ещё не ставшие узлом, или с ошибкой — показываем отдельно сверху
const pending = computed(() => (d.value?.installs || []).filter((i) => i.status !== 'done' || !i.node_id))

// пока идёт установка — обновляем каждые 3 секунды
let timer = null
watch(busy, (v) => {
  clearInterval(timer)
  timer = v ? setInterval(() => page.run(), 3000) : null
}, { immediate: true })
onBeforeUnmount(() => clearInterval(timer))
watch(() => d.value?.installs?.map((i) => i.status).join(), (now, old) => {
  if (old && now !== old) diagram.value?.reload()
})

// одна команда для сервера: папка ключей + наш ключ
const keyCmd = computed(() => d.value?.public_key
  ? `mkdir -p /root/.ssh && chmod 700 /root/.ssh && echo '${d.value.public_key}' >> /root/.ssh/authorized_keys && chmod 600 /root/.ssh/authorized_keys`
  : '')

function copy(text) {
  navigator.clipboard?.writeText(text)
  notice.value = 'Скопировано.'
}

// ---------- новый сервер ----------
const addOpen = ref(false)
const srv = reactive({ ip: '', ssh_port: 22, pool: 'bulk', hostname: '', title: '' })
const addBox = ref(null)
function openAdd() {
  addOpen.value = true
  extOpen.value = false
  setTimeout(() => addBox.value?.scrollIntoView({ behavior: 'smooth', block: 'start' }), 50)
}
async function addServer() {
  const payload = { ...srv, ssh_port: Number(srv.ssh_port) }
  if (await action.run(() => adminApi.addServer(payload))) {
    notice.value = `Сервер ${srv.ip} поставлен в очередь на установку. Ход установки — ниже.`
    Object.assign(srv, { ip: '', hostname: '', title: '' })
    addOpen.value = false
    page.run()
  }
}
async function retry(i) {
  if (await action.run(() => adminApi.retryServer(i.id))) page.run()
}
async function remove(i) {
  if (!confirm(`Убрать установку ${i.ip} из списка? Сам сервер не трогаем.`)) return
  if (await action.run(() => adminApi.deleteServer(i.id))) page.run()
}
const dns = reactive({})
async function checkDns(i) {
  const res = await action.run(() => adminApi.serverDns(i.id))
  if (res) dns[i.id] = res
}
const showLog = reactive({})

// ---------- прогрев ----------
async function warmup(n) {
  let res = await action.run(() => adminApi.nodeWarmup(n.id, false))
  if (!res && action.error.value && confirm('Узел пока не отвечает по HTTPS (обычно ждёт DNS-запись и сертификат). '
      + 'Всё равно включить прогрев? Письма пойдут, когда узел оживёт.')) {
    action.error.value = ''
    res = await action.run(() => adminApi.nodeWarmup(n.id, true))
  }
  if (res) {
    notice.value = res.ips ? `${n.name}: ${res.ips} IP отправлены на прогрев. Потолки растут сами день за днём.` : `${n.name}: узел включён.`
    page.run()
    diagram.value?.reload()
  }
}

// ---------- личный сервер клиента ----------
async function setOwner(n, value) {
  const orgId = value ? Number(value) : null
  const name = orgId ? d.value.orgs.find((o) => o.id === orgId)?.name : ''
  const text = orgId
    ? `Сделать ${n.name} личным сервером «${name}»? Его IP перестанут работать на общие пулы — через них пойдут только письма этого клиента.`
    : `Сделать ${n.name} снова общим? Его IP вернутся в свои пулы.`
  if (!confirm(text)) { page.run(); return }
  if (await action.run(() => adminApi.setNodeOwner(n.id, orgId))) {
    notice.value = orgId ? `${n.name} — личный сервер «${name}».` : `${n.name} снова общий.`
    page.run()
    diagram.value?.reload()
  }
}

// ---------- внешний SMTP ----------
const extOpen = ref(false)
const extBox = ref(null)
const emptyExt = () => ({ name: '', title: '', host: '', port: 587, username: '', password: '', daily_limit: 0, priority: 100 })
const ext = reactive(emptyExt())
function openExt() {
  extOpen.value = true
  addOpen.value = false
  setTimeout(() => extBox.value?.scrollIntoView({ behavior: 'smooth', block: 'start' }), 50)
}
async function addExt() {
  const payload = { ...ext, port: Number(ext.port), daily_limit: Number(ext.daily_limit), priority: Number(ext.priority) }
  const res = await action.run(() => adminApi.saveExternal(null, payload))
  if (!res) return
  const check = await action.run(() => adminApi.checkExternal(res.id))
  if (check?.ok) {
    await action.run(() => adminApi.setExternalEnabled(res.id, true))
    notice.value = `«${ext.title || ext.name}» подключён и проверен. Протяните к нему стрелку на схеме, чтобы отдать часть потока.`
  } else {
    notice.value = `«${ext.title || ext.name}» сохранён, но проверка входа не прошла — он выключен. Поправьте данные во вкладке «IP и прогрев».`
  }
  Object.assign(ext, emptyExt())
  extOpen.value = false
  diagram.value?.reload()
}
</script>

<template>
  <div>
    <div class="page-head">
      <div>
        <h1>Серверы и потоки</h1>
        <p>Куда уходят письма, какие серверы их отправляют и что сейчас греется.</p>
      </div>
      <div class="row">
        <button class="btn" @click="openAdd"><Icon name="plus" :size="16" /> Добавить сервер</button>
        <button class="btn ghost" @click="openExt"><Icon name="external" :size="16" /> Внешний SMTP</button>
      </div>
    </div>
    <p v-if="action.error.value" class="error">{{ action.error.value }}</p>
    <p v-if="notice" class="notice small">{{ notice }}</p>

    <div class="card">
      <h2>Схема потоков</h2>
      <FlowDiagram ref="diagram" @changed="page.run()" @add-server="openAdd" @add-external="openExt" />
    </div>

    <!-- добавление сервера -->
    <div v-if="addOpen && d" ref="addBox" class="card">
      <div class="row between"><h2>Новый сервер</h2>
        <button class="link" aria-label="Закрыть" @click="addOpen = false"><Icon name="x" /></button></div>
      <ol class="how">
        <li>Купите VPS (Ubuntu 22.04/24.04 или Debian 12) с открытым 25-м портом.</li>
        <li>Выполните на сервере под root:
          <div class="key-row">
            <code class="key">{{ keyCmd }}</code>
            <button type="button" class="btn ghost sm" @click="copy(keyCmd)"><Icon name="copy" :size="15" /> Копировать</button>
          </div>
        </li>
        <li>Впишите IP ниже — установку сделаем сами, потом подскажем DNS-записи.</li>
      </ol>
      <form class="row wrap form-row" @submit.prevent="addServer">
        <label>IP сервера<input v-model.trim="srv.ip" required placeholder="203.0.113.10" /></label>
        <label>SSH-порт<input v-model="srv.ssh_port" type="number" min="1" max="65535" class="short" /></label>
        <label>Пул
          <select v-model="srv.pool"><option v-for="p in d.pools" :key="p" :value="p">{{ POOLS[p] || p }}</option></select>
        </label>
        <label>Имя сервера (необязательно)<input v-model.trim="srv.hostname" :placeholder="`mtaN.${d.root_domain}`" /></label>
        <label>Подпись<input v-model.trim="srv.title" placeholder="Например: Hetzner #2" /></label>
        <button class="btn" :disabled="action.loading.value"><Icon name="rocket" :size="16" /> Установить</button>
      </form>
      <p class="muted small">Пароли от серверов мы не храним — только этот ключ. После установки IP стоят на паузе, пока вы не нажмёте «На прогрев».</p>
    </div>

    <!-- внешний SMTP -->
    <div v-if="extOpen" ref="extBox" class="card">
      <div class="row between"><h2>Внешний SMTP</h2>
        <button class="link" aria-label="Закрыть" @click="extOpen = false"><Icon name="x" /></button></div>
      <p class="muted small">Чужой сервис отправки (Unisender, SendPulse, Mailgun и т. п.). На него можно отдать часть потока или сделать его запасным выходом.</p>
      <form @submit.prevent="addExt">
        <div class="row wrap form-row">
          <label>Код<input v-model.trim="ext.name" required pattern="[a-z0-9-]{1,30}" placeholder="unisender" /></label>
          <label>Название<input v-model.trim="ext.title" placeholder="Unisender" /></label>
          <label class="grow">Сервер SMTP<input v-model.trim="ext.host" required placeholder="smtp.example.com" /></label>
          <label>Порт<input v-model="ext.port" type="number" min="1" max="65535" class="short" /></label>
        </div>
        <div class="row wrap form-row">
          <label>Логин<input v-model="ext.username" autocomplete="off" /></label>
          <label>Пароль<input v-model="ext.password" type="password" autocomplete="new-password" /></label>
          <label>Писем в сутки (0 — без лимита)<input v-model="ext.daily_limit" type="number" min="0" /></label>
          <button class="btn" :disabled="action.loading.value">Подключить и проверить</button>
        </div>
      </form>
    </div>

    <!-- установки в процессе -->
    <div v-for="i in pending" :key="'i' + i.id" class="card install">
      <div class="row between wrap">
        <div>
          <b>{{ i.title || i.hostname }}</b> <code>{{ i.ip }}</code>
          <span class="badge" :class="{ ok: i.status === 'done', bad: i.status === 'failed', info: i.status === 'running', warn: i.status === 'queued' }">{{ STATUS[i.status] }}</span>
          <div class="muted small">{{ i.hostname }} · пул «{{ POOLS[i.pool] || i.pool }}» · начато {{ fmt(i.created_at) }}</div>
        </div>
        <div class="row">
          <button class="link small" @click="showLog[i.id] = !showLog[i.id]">{{ showLog[i.id] ? 'Скрыть журнал' : 'Журнал' }}</button>
          <button v-if="i.status === 'failed'" class="btn sm" @click="retry(i)"><Icon name="refresh" :size="15" /> Повторить</button>
          <button v-if="i.status !== 'running'" class="link danger small" @click="remove(i)">Убрать</button>
        </div>
      </div>
      <div class="steps-line">
        <span v-for="(s, k) in d.steps" :key="s[0]" class="st"
              :class="{ done: i.status === 'done' || k < stepIndex(i), now: i.status !== 'done' && k === stepIndex(i), bad: i.status === 'failed' && k === stepIndex(i) }">
          <i></i>{{ s[1] }}
        </span>
      </div>
      <p v-if="i.status === 'running'" class="small muted">Сейчас: {{ stepTitle(i) }}…</p>
      <p v-if="i.error" class="error small">{{ i.error }}</p>
      <pre v-if="showLog[i.id] || i.status === 'failed'" class="log">{{ i.log || 'журнал пуст' }}</pre>
    </div>

    <!-- серверы -->
    <div v-if="d" class="card">
      <h2>Серверы</h2>
      <div v-if="!d.nodes.length" class="empty"><b>Серверов пока нет</b>Нажмите «Добавить сервер» — поставим всё сами.</div>
      <div v-for="n in d.nodes" :key="n.id" class="node-row">
        <div class="row between wrap">
          <div>
            <span class="dot" :class="alive(n) ? 'ok' : 'bad'"></span>
            <b>{{ installOf(n)?.title || n.name }}</b>
            <span class="muted small"> · {{ n.name }} · {{ alive(n) ? 'на связи' : 'нет связи с ' + fmt(n.last_seen_at) }}</span>
            <span v-if="!n.enabled" class="badge">выключен</span>
            <span v-if="n.org_id" class="badge info">личный: {{ n.org_name }}</span>
          </div>
          <div class="row">
            <label class="inline small">Чей сервер
              <select :value="n.org_id || ''" :disabled="action.loading.value" @change="setOwner(n, $event.target.value)">
                <option value="">общий</option>
                <option v-for="o in d.orgs" :key="o.id" :value="o.id">личный: {{ o.name }}</option>
              </select>
            </label>
            <button v-if="!n.enabled || nodeIps(n).some((a) => a.status === 'paused')" class="btn sm" :disabled="action.loading.value"
                    @click="warmup(n)"><Icon name="flame" :size="15" /> На прогрев</button>
            <button v-if="installOf(n)" class="btn ghost sm" @click="checkDns(installOf(n))">Проверить DNS</button>
          </div>
        </div>
        <div class="chips">
          <span v-for="a in nodeIps(n)" :key="a.id" class="ipchip">
            <code>{{ a.ip }}</code> {{ IP_STATUS[a.status] || a.status }}<template v-if="a.warm_day">, день {{ a.warm_day }}</template>
            · {{ n.org_id ? 'личный' : POOLS[a.pool] || a.pool }}<span v-if="a.ptr_ok === false" class="danger"> · PTR не настроен</span>
          </span>
          <span v-if="!nodeIps(n).length" class="muted small">IP не привязаны.</span>
        </div>
        <details v-if="installOf(n)?.dns?.length" class="dns">
          <summary class="small">DNS-записи для этого сервера</summary>
          <div class="table-wrap">
            <table>
              <tr><th>Тип</th><th>Где</th><th>Имя</th><th>Значение</th></tr>
              <tr v-for="(h, k) in installOf(n).dns" :key="k">
                <td><b>{{ h.kind }}</b></td><td class="small">{{ h.where }}</td>
                <td><code>{{ h.name }}</code></td><td><code class="wrap">{{ h.value }}</code></td>
              </tr>
            </table>
          </div>
        </details>
        <p v-if="installOf(n) && dns[installOf(n).id]" class="small">
          <template v-for="r in dns[installOf(n).id].items" :key="r.ip">
            <code>{{ r.ip }}</code> — A-запись <span :class="r.a_ok ? '' : 'danger'">{{ r.a_ok ? 'ок' : 'нет' }}</span>,
            PTR <span :class="r.ptr_ok ? '' : 'danger'">{{ r.ptr_ok ? 'ок' : 'нет' }}</span>.
          </template>
          <span v-if="!dns[installOf(n).id].ok" class="muted"> DNS обновляется до часа — проверьте позже.</span>
        </p>
      </div>
      <p class="muted small">Тонкие настройки — веса IP, потолки прогрева, ручное добавление узлов — во вкладке
        <button class="link" @click="emit('go', 'infra')">«IP и прогрев»</button>.</p>
    </div>
  </div>
</template>

<style scoped>
.how { margin: 0 0 14px; padding-left: 20px; display: flex; flex-direction: column; gap: 8px; }
.key-row { display: flex; gap: 8px; align-items: center; margin: 6px 0; }
.key { word-break: break-all; flex: 1; }
.form-row { align-items: flex-end; margin-bottom: 10px; }
.install { border-left: 4px solid var(--accent); }
.steps-line { display: flex; flex-wrap: wrap; gap: 6px 14px; margin: 12px 0 4px; }
.st { display: inline-flex; align-items: center; gap: 6px; font-size: 12.5px; color: var(--muted); }
.st i { width: 10px; height: 10px; border-radius: 50%; background: var(--border-strong); }
.st.done { color: var(--text); }
.st.done i { background: #22b35e; }
.st.now { color: var(--accent-dark); font-weight: 600; }
.st.now i { background: var(--accent); box-shadow: 0 0 0 4px var(--accent-soft); }
.st.bad { color: var(--danger); }
.st.bad i { background: var(--danger); box-shadow: 0 0 0 4px var(--danger-soft); }
.node-row { padding: 12px 0; border-top: 1px solid var(--border); }
.node-row:first-of-type { border-top: 0; }
.chips { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 8px; }
.ipchip { font-size: 12.5px; background: var(--surface-2); border: 1px solid var(--border); border-radius: 99px; padding: 3px 10px; }
.ipchip code { border: 0; background: none; padding: 0; }
.dns { margin-top: 8px; }
.dns summary { cursor: pointer; color: var(--accent-dark); }
</style>
