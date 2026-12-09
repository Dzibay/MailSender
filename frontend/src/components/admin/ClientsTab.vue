<script setup>
import { onMounted, reactive, ref } from 'vue'
import { adminApi } from '../../api/admin'
import { useAsync } from '../../composables/useAsync'

const emit = defineEmits(['changed'])
const STATUS = { review: 'на проверке', active: 'активен', paused: 'на паузе', blocked: 'заблокирован' }
const KIND = { topup: 'пополнение', charge: 'списание', manual: 'вручную' }

const list = useAsync(() => adminApi.clients())
const tariffs = useAsync(() => adminApi.tariffs())
const action = useAsync((fn) => fn())
const notice = ref('')
onMounted(() => { list.run(); tariffs.run() })
const reload = () => { list.run(); emit('changed') }

const newClient = reactive({ email: '', password: '', org_name: '', is_client: true })
async function createClient() {
  if (await action.run(() => adminApi.createClient(newClient))) {
    Object.assign(newClient, { email: '', password: '', org_name: '', is_client: true })
    reload()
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
    is_client: c.is_client, tariff_id: c.tariff_id ?? '', note: c.note || '',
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
const fmt = (d) => (d ? new Date(d).toLocaleString('ru-RU') : '—')
const rub = (v) => `${Number(v || 0).toLocaleString('ru-RU', { maximumFractionDigits: 2 })} ₽`
</script>

<template>
  <div>
    <form class="card row wrap" @submit.prevent="createClient">
      <input v-model="newClient.org_name" placeholder="Название" required minlength="2" />
      <input v-model="newClient.email" type="email" placeholder="Почта владельца" required />
      <input v-model="newClient.password" type="text" placeholder="Пароль (от 10 символов)" required />
      <label class="row small"><input v-model="newClient.is_client" type="checkbox" /> сторонний клиент</label>
      <button class="btn" :disabled="action.loading.value">Добавить</button>
    </form>
    <div class="row between">
      <p class="muted small">Сторонний клиент — тариф, отдельный пул IP, автопауза при плохой базе. Свой бренд — только тревоги.</p>
      <button class="btn ghost" :disabled="action.loading.value" @click="score">Пересчитать оценки</button>
    </div>
    <p v-if="action.error.value" class="error">{{ action.error.value }}</p>
    <p v-if="notice" class="muted">{{ notice }}</p>

    <table v-if="list.data.value">
      <tr><th>#</th><th>Название</th><th>Владелец</th><th>Статус</th><th>Оценка</th><th>Сегодня / лимит</th><th>Тариф</th><th>Баланс</th><th></th></tr>
      <template v-for="c in list.data.value" :key="c.id">
        <tr>
          <td>{{ c.id }}</td>
          <td>{{ c.name }} <span v-if="!c.is_client" class="badge">свой</span></td>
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
                <label class="row small"><input v-model="form.is_client" type="checkbox" /> сторонний клиент</label>
              </div>
              <label>Заметка<textarea v-model="form.note" rows="2" maxlength="1000" /></label>
              <button class="btn" :disabled="action.loading.value">Сохранить</button>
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
