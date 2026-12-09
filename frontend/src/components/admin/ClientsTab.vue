<script setup>
import { computed, onMounted, reactive, ref } from 'vue'
import { adminApi } from '../../api/admin'
import { useAsync } from '../../composables/useAsync'

const emit = defineEmits(['changed'])
const STATUS = { review: 'на проверке', active: 'активен', paused: 'на паузе', blocked: 'заблокирован' }
const KIND = { topup: 'пополнение', charge: 'списание', manual: 'вручную' }
const TRUST_MODE = { auto: 'переводит рейтинг', manual: 'закреплён вручную' }
const TRUST = { start: 'стартовые пулы', trusted: 'основные пулы' }

const list = useAsync(() => adminApi.clients())
const tariffs = useAsync(() => adminApi.tariffs())
const action = useAsync((fn) => fn())
const notice = ref('')
onMounted(() => { list.run(); tariffs.run(); loadPolicy() })
const reload = () => { list.run(); emit('changed') }

// ---------- Доска уровней: стартовые пулы → основные; личный сервер — отдельно ----------
const COLUMNS = [
  { key: 'start', title: 'Стартовые пулы', hint: 'новые и сомнительные: start-transactional / start-bulk' },
  { key: 'trusted', title: 'Основные пулы', hint: 'проверенные: transactional / bulk' },
  { key: 'own', title: 'Личный сервер', hint: 'свои IP клиента — выше уровней' },
]
const board = computed(() => {
  const cols = { start: [], trusted: [], own: [] }
  for (const c of list.data.value || []) cols[c.own_nodes?.length ? 'own' : (c.trust === 'trusted' ? 'trusted' : 'start')].push(c)
  return cols
})
const dragId = ref(null)
const over = ref('')
function drop(level) {
  const c = (list.data.value || []).find((x) => x.id === dragId.value)
  dragId.value = null
  over.value = ''
  if (c && level !== 'own' && c.trust !== level) moveTo(c, level)
}
async function moveTo(c, level) {
  const prev = c.trust
  c.trust = level   // сразу на новом месте, без мигания
  if (await action.run(() => adminApi.updateClient(c.id, { trust: level }))) {
    notice.value = `«${c.name}» → ${TRUST[level]}.`
    reload()
  } else c.trust = prev
}
async function toggleLock(c) {
  const mode = c.trust_mode === 'manual' ? 'auto' : 'manual'
  if (await action.run(() => adminApi.updateClient(c.id, { trust_mode: mode }))) reload()
}

// куда попадают новые клиенты и переводит ли их рейтинг сам
const policy = reactive({ new_client_trust: 'start', trust_auto: '1' })
async function loadPolicy() {
  const res = await action.run(() => adminApi.settings())
  for (const it of res?.items || []) if (it.key in policy) policy[it.key] = it.value
}
async function savePolicy(key, value) {
  policy[key] = value
  if (await action.run(() => adminApi.saveSettings({ [key]: value }))) notice.value = 'Сохранено.'
}

// пароль без похожих символов (l/1, O/0), чтобы его можно было продиктовать
const genPassword = () => {
  const abc = 'abcdefghijkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789'
  const r = crypto.getRandomValues(new Uint32Array(12))
  return Array.from(r, (x) => abc[x % abc.length]).join('')
}
// что передать клиенту после создания или смены пароля
const creds = ref(null)
const copied = ref(false)
async function copyCreds() {
  await navigator.clipboard.writeText(`Вход: ${location.origin}/login\nПочта: ${creds.value.email}\nПароль: ${creds.value.password}`)
  copied.value = true
}

const newClient = reactive({ email: '', password: '', org_name: '', trust: '', trust_mode: 'auto' })
async function createClient() {
  const sent = { ...newClient, email: newClient.email.trim(), password: newClient.password.trim(), trust: newClient.trust || null }
  if (await action.run(() => adminApi.createClient(sent))) {
    creds.value = { email: sent.email.toLowerCase(), password: sent.password }
    copied.value = false
    Object.assign(newClient, { email: '', password: '', org_name: '', trust: '', trust_mode: 'auto' })
    reload()
  }
}
const newPassword = ref('')
async function setPassword() {
  const pw = newPassword.value.trim()
  const res = await action.run(() => adminApi.clientPassword(open.value, pw))
  if (res) {
    creds.value = { email: res.email, password: pw }
    copied.value = false
    newPassword.value = ''
  }
}

// карточка клиента
const open = ref(null)
const form = reactive({})
const billing = useAsync((id) => adminApi.clientBilling(id))
const bal = reactive({ amount: '', note: '' })
function edit(c) {
  open.value = c.id
  Object.assign(form, {
    name: c.name, status: c.status, paused_reason: c.paused_reason || '', daily_limit: c.daily_limit,
    trust: c.trust, trust_mode: c.trust_mode, tariff_id: c.tariff_id ?? '', note: c.note || '', own_fallback: c.own_fallback || 'wait',
  })
  billing.run(c.id)
}
async function save() {
  const payload = { ...form, tariff_id: form.tariff_id === '' ? null : Number(form.tariff_id), set_tariff: true }
  if (await action.run(() => adminApi.updateClient(open.value, payload))) {
    notice.value = 'Сохранено.'
    reload()
  }
}
async function adjust() {
  const amount = Number(String(bal.amount).replace(',', '.'))
  if (!amount) return
  if (await action.run(() => adminApi.adjustBalance(open.value, amount, bal.note))) {
    Object.assign(bal, { amount: '', note: '' })
    billing.run(open.value)
    reload()
  }
}
async function score() {
  const res = await action.run(() => adminApi.scoreClients())
  if (res) {
    notice.value = res.paused.length ? `Поставлено на паузу: ${res.paused.length}` : 'Оценки пересчитаны.'
    reload()
  }
}
const origin = location.origin
const fmt = (d) => (d ? new Date(d).toLocaleString('ru-RU') : '—')
const rub = (v) => `${Number(v || 0).toLocaleString('ru-RU', { maximumFractionDigits: 2 })} ₽`
</script>

<template>
  <div>
    <form class="card row wrap" @submit.prevent="createClient">
      <input v-model="newClient.org_name" placeholder="Название" required minlength="2" />
      <input v-model="newClient.email" type="email" placeholder="Почта владельца" required />
      <input v-model="newClient.password" type="text" placeholder="Пароль (от 10 символов)" required minlength="10"
             autocomplete="off" autocapitalize="off" autocorrect="off" spellcheck="false" />
      <button type="button" class="link small" @click="newClient.password = genPassword()">Придумать</button>
      <label class="small">Пулы
        <select v-model="newClient.trust">
          <option value="">как для всех новых ({{ TRUST[policy.new_client_trust] }})</option>
          <option v-for="(l, k) in TRUST" :key="k" :value="k">{{ l }}</option>
        </select>
      </label>
      <label class="small">Уровень
        <select v-model="newClient.trust_mode"><option v-for="(l, k) in TRUST_MODE" :key="k" :value="k">{{ l }}</option></select>
      </label>
      <button class="btn" :disabled="action.loading.value">Добавить</button>
    </form>
    <div v-if="creds" class="notice creds">
      <div>
        <b>Передайте клиенту данные для входа</b>
        <div class="small">Вход: <code>{{ `${origin}/login` }}</code> · почта: <code>{{ creds.email }}</code> · пароль: <code>{{ creds.password }}</code></div>
        <div class="small muted">Пароль показывается один раз — потом его не увидеть, только задать новый.</div>
      </div>
      <div class="row">
        <button class="btn ghost sm" @click="copyCreds">{{ copied ? 'Скопировано' : 'Копировать' }}</button>
        <button class="link small" @click="creds = null">Скрыть</button>
      </div>
    </div>
    <div class="card">
      <div class="row wrap between">
        <div class="row wrap">
          <label class="small">Новых клиентов — в
            <select :value="policy.new_client_trust" @change="savePolicy('new_client_trust', $event.target.value)">
              <option value="start">стартовые пулы</option>
              <option value="trusted">основные пулы</option>
            </select>
          </label>
          <label class="small inline">
            <input type="checkbox" :checked="policy.trust_auto !== '0'"
                   @change="savePolicy('trust_auto', $event.target.checked ? '1' : '0')" />
            переводить по рейтингу
          </label>
        </div>
        <button class="btn ghost" :disabled="action.loading.value" @click="score">Пересчитать оценки</button>
      </div>
      <p class="muted small">Перетащите клиента между колонками, чтобы перевести его. По рейтингу: хорошая оценка за месяц
        (и не меньше «trust_min_days» дней на уровне) — в основные, плохая за неделю — обратно в стартовые.
        «Закреплён» — рейтинг уровень не трогает; закреплённого в основных не ставим на автопаузу, только тревога.</p>
      <div v-if="list.data.value" class="board">
        <div v-for="col in COLUMNS" :key="col.key" class="col" :class="{ over: over === col.key, fixed: col.key === 'own' }"
             @dragover.prevent="col.key !== 'own' && (over = col.key)" @dragleave="over = ''" @drop.prevent="drop(col.key)">
          <div class="col-head"><b>{{ col.title }}</b> <span class="muted small">{{ board[col.key].length }}</span>
            <div class="small muted">{{ col.hint }}</div></div>
          <div v-for="c in board[col.key]" :key="c.id" class="chip" :draggable="col.key !== 'own'"
               :class="{ paused: c.status !== 'active' }"
               @dragstart="dragId = c.id" @dragend="dragId = null; over = ''">
            <span class="grow">{{ c.name }}<span class="small muted"> · {{ c.score ?? '—' }}</span></span>
            <button v-if="col.key !== 'own'" class="link small"
                    :title="c.trust_mode === 'manual' ? 'Закреплён — нажмите, чтобы рейтинг снова переводил' : 'Переводит рейтинг — нажмите, чтобы закрепить'"
                    @click="toggleLock(c)">{{ c.trust_mode === 'manual' ? 'закреплён' : 'авто' }}</button>
            <button v-if="col.key === 'start'" class="link small" title="Перевести в основные" @click="moveTo(c, 'trusted')">→</button>
            <button v-if="col.key === 'trusted'" class="link small" title="Вернуть в стартовые" @click="moveTo(c, 'start')">←</button>
          </div>
          <p v-if="!board[col.key].length" class="small muted">пусто</p>
        </div>
      </div>
    </div>
    <p v-if="action.error.value" class="error">{{ action.error.value }}</p>
    <p v-if="notice" class="muted">{{ notice }}</p>

    <table v-if="list.data.value">
      <tr><th>#</th><th>Название</th><th>Владелец</th><th>Статус</th><th>Оценка</th><th>Сегодня / лимит</th><th>Тариф</th><th>Баланс</th><th></th></tr>
      <template v-for="c in list.data.value" :key="c.id">
        <tr>
          <td>{{ c.id }}</td>
          <td>{{ c.name }} <span v-if="c.own_nodes?.length" class="badge info">личный сервер</span>
            <span v-else class="badge" :class="{ ok: c.trust === 'trusted' }" :title="TRUST_MODE[c.trust_mode]">{{ c.trust === 'trusted' ? 'основной' : 'стартовый' }}{{ c.trust_mode === 'manual' ? ', закреплён' : '' }}</span></td>
          <td>{{ c.owner_email }}</td>
          <td>{{ STATUS[c.status] || c.status }}<div v-if="c.paused_reason" class="small muted">{{ c.paused_reason }}</div></td>
          <td :title="JSON.stringify(c.score_details || {})">{{ c.score ?? '—' }}</td>
          <td>{{ c.sent_today }} / {{ c.daily_limit || '∞' }}</td>
          <td>{{ c.tariff_name || '—' }}</td>
          <td>{{ rub(c.balance) }}</td>
          <td><button class="link" @click="open === c.id ? (open = null) : edit(c)">{{ open === c.id ? 'Закрыть' : 'Изменить' }}</button></td>
        </tr>
        <tr v-if="open === c.id">
          <td colspan="9">
            <form class="card" @submit.prevent="save">
              <div class="row wrap">
                <label>Название<input v-model="form.name" required minlength="2" /></label>
                <label>Статус
                  <select v-model="form.status"><option v-for="(l, k) in STATUS" :key="k" :value="k">{{ l }}</option></select>
                </label>
                <label v-if="form.status === 'paused' || form.status === 'blocked'" class="grow">Причина<input v-model="form.paused_reason" /></label>
                <label>Лимит в сутки (0 — без лимита)<input v-model.number="form.daily_limit" type="number" min="0" /></label>
                <label>Тариф
                  <select v-model="form.tariff_id">
                    <option value="">без тарифа (бесплатно)</option>
                    <option v-for="t in tariffs.data.value || []" :key="t.id" :value="t.id">{{ t.name }} — {{ rub(t.price_per_1000) }}/1000</option>
                  </select>
                </label>
                <label>Пулы
                  <select v-model="form.trust"><option v-for="(l, k) in TRUST" :key="k" :value="k">{{ l }}</option></select>
                </label>
                <label>Уровень
                  <select v-model="form.trust_mode"><option v-for="(l, k) in TRUST_MODE" :key="k" :value="k">{{ l }}</option></select>
                </label>
              </div>
              <div v-if="c.own_nodes?.length" class="row wrap own">
                <span class="badge info">личный сервер</span>
                <label>Если личный сервер недоступен
                  <select v-model="form.own_fallback">
                    <option value="wait">письма ждут его</option>
                    <option value="shared">отправлять по общей схеме</option>
                  </select>
                </label>
              </div>
              <p v-else class="small muted">Личного сервера нет. Закрепить сервер за клиентом — в «Серверы и потоки», у сервера поле «Чей сервер».</p>
              <label>Заметка<textarea v-model="form.note" rows="2" maxlength="1000" /></label>
              <button class="btn" :disabled="action.loading.value">Сохранить</button>
            </form>

            <form class="card row wrap" @submit.prevent="setPassword">
              <b>Пароль владельца</b>
              <input v-model="newPassword" type="text" placeholder="Новый пароль (от 10 символов)" required minlength="10"
                     autocomplete="off" autocapitalize="off" autocorrect="off" spellcheck="false" />
              <button type="button" class="link small" @click="newPassword = genPassword()">Придумать</button>
              <button class="btn ghost" :disabled="action.loading.value">Задать пароль</button>
              <span class="small muted">Клиента разлогинит на всех устройствах.</span>
            </form>

            <div v-if="billing.data.value" class="card">
              <h3>Баланс: {{ rub(billing.data.value.balance) }}
                <span v-if="billing.data.value.letters_left != null" class="muted small">≈ {{ billing.data.value.letters_left }} писем</span>
              </h3>
              <form class="row wrap" @submit.prevent="adjust">
                <input v-model="bal.amount" placeholder="Сумма, ₽ (минус — списать)" required />
                <input v-model="bal.note" class="grow" placeholder="Комментарий" maxlength="300" />
                <button class="btn ghost" :disabled="action.loading.value">Изменить баланс</button>
              </form>
              <table v-if="billing.data.value.ledger.length" class="small">
                <tr v-for="l in billing.data.value.ledger" :key="l.id">
                  <td>{{ fmt(l.updated_at || l.created_at) }}</td><td>{{ KIND[l.kind] || l.kind }}</td>
                  <td>{{ rub(l.amount) }}</td><td>{{ l.messages ? l.messages + ' писем' : '' }}</td><td>{{ l.note }}</td>
                </tr>
              </table>
            </div>
          </td>
        </tr>
      </template>
    </table>
  </div>
</template>

<style scoped>
.creds { display: flex; justify-content: space-between; align-items: center; gap: 12px; flex-wrap: wrap; }
.creds code { user-select: all; }
.board { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 12px; margin-top: 10px; }
.col { border: 1px dashed var(--border); border-radius: var(--radius-sm); padding: 10px; min-height: 90px;
  display: flex; flex-direction: column; gap: 6px; background: var(--surface-2); }
.col.over { border-color: var(--accent); background: var(--accent-soft); }
.col.fixed { border-style: solid; }
.col-head { margin-bottom: 4px; }
.chip { display: flex; align-items: center; gap: 8px; background: var(--surface, #fff); border: 1px solid var(--border);
  border-radius: var(--radius-sm); padding: 6px 8px; font-size: 14px; }
.chip[draggable='true'] { cursor: grab; }
.chip.paused { opacity: .6; }
.chip .grow { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
label.inline { flex-direction: row; align-items: center; gap: 6px; }
@media (max-width: 800px) { .board { grid-template-columns: 1fr; } }
</style>
