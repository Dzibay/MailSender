<script setup>
import { onMounted, reactive, ref } from 'vue'
import { adminApi } from '../../api/admin'
import { useAsync } from '../../composables/useAsync'

// scoped — кабинет клиента: одна организация, api = orgApi(id), без выбора клиента и админских кнопок
const props = defineProps({
  orgs: { type: Array, default: () => [] },
  api: { type: Object, default: () => adminApi },
  scoped: Boolean,
  readonly: Boolean,
})

const EVENTS = {
  delivered: 'доставлено', bounced: 'отказ', deferred: 'отложено', failed: 'не отправлено',
  complained: 'жалоба', unsubscribed: 'отписка', suppressed: 'адрес подавлен',
  opened: 'открыто', clicked: 'переход по ссылке',
}
const DEFAULT = ['delivered', 'bounced', 'failed', 'complained', 'unsubscribed']

const list = useAsync(() => props.api.webhooks())
const action = useAsync((fn) => fn())
const notice = ref('')
const secret = ref(null)
onMounted(() => list.run())

const form = reactive({ org_id: '', url: '', events: [...DEFAULT] })
async function create() {
  const res = await action.run(() => props.api.createWebhook(form))
  if (res) {
    secret.value = { id: res.id, value: res.secret }
    Object.assign(form, { url: '', events: [...DEFAULT] })
    list.run()
  }
}
async function toggle(w) {
  if (await action.run(() => props.api.updateWebhook(w.id, { enabled: !w.enabled }))) list.run()
}
async function test(w) {
  const res = await action.run(() => props.api.testWebhook(w.id))
  if (res) notice.value = res.ok ? `Тест дошёл: ${res.response}` : `Тест не дошёл: ${res.response}`
}
async function showSecret(w) {
  const res = await action.run(() => props.api.webhookSecret(w.id))
  if (res) secret.value = { id: w.id, value: res.secret }
}
async function remove(w) {
  if (!confirm(`Удалить вебхук ${w.url}? Недоставленные события пропадут.`)) return
  if (await action.run(() => props.api.deleteWebhook(w.id))) list.run()
}
const fmt = (d) => (d ? new Date(d).toLocaleString('ru-RU') : '—')
</script>

<template>
  <p class="muted small">
    POST на адрес клиента, тело <code>{"events": [...]}</code>, подпись в заголовке
    <code>X-Pochtar-Signature: t=…,v1=HMAC-SHA256(secret, "t.тело")</code>. Нет ответа 2xx — повторы до суток,
    потом вебхук выключается и приходит тревога.
  </p>

  <form class="card" @submit.prevent="create">
    <div class="row wrap">
      <select v-if="!props.scoped" v-model="form.org_id" required>
        <option value="" disabled>Клиент</option>
        <option v-for="o in props.orgs" :key="o.id" :value="o.id">{{ o.name }}</option>
      </select>
      <input v-model="form.url" type="url" placeholder="https://example.ru/pochtar-events" class="grow" required />
      <button class="btn" :disabled="action.loading.value || !form.events.length">Добавить вебхук</button>
    </div>
    <div class="row wrap small">
      <label v-for="(label, key) in EVENTS" :key="key" class="check">
        <input v-model="form.events" type="checkbox" :value="key" /> {{ label }}
      </label>
    </div>
  </form>
  <p v-if="action.error.value" class="error">{{ action.error.value }}</p>
  <p v-if="notice" class="muted">{{ notice }}</p>
  <div v-if="secret" class="card">
    <p>Секрет вебхука #{{ secret.id }} — для проверки подписи на стороне клиента:</p>
    <code class="wrap">{{ secret.value }}</code>
    <button class="link" @click="secret = null">Скрыть</button>
  </div>

  <table v-if="list.data.value?.length">
    <tr><th v-if="!props.scoped">Клиент</th><th>Адрес</th><th>События</th><th>Состояние</th><th></th></tr>
    <tr v-for="w in list.data.value" :key="w.id">
      <td v-if="!props.scoped">{{ w.org_name }}</td>
      <td class="small"><code class="wrap">{{ w.url }}</code></td>
      <td class="small">{{ w.events.map((e) => EVENTS[e] || e).join(', ') }}</td>
      <td class="small">
        <span class="badge" :class="w.enabled ? 'delivered' : 'failed'">{{ w.enabled ? 'включён' : 'выключен' }}</span>
        <div v-if="w.pending" class="muted">в очереди: {{ w.pending }}</div>
        <div class="muted">успех: {{ fmt(w.last_success_at) }}</div>
        <div v-if="w.last_error" class="error">{{ w.last_error }}</div>
        <div v-if="w.disabled_reason" class="muted">{{ w.disabled_reason }}</div>
      </td>
      <td class="small">
        <button class="link" @click="test(w)">Тест</button>
        <button class="link" @click="toggle(w)">{{ w.enabled ? 'Выключить' : 'Включить' }}</button>
        <button class="link" @click="showSecret(w)">Секрет</button>
        <button class="link" @click="remove(w)">Удалить</button>
      </td>
    </tr>
  </table>
  <p v-else-if="list.data.value" class="muted">Вебхуков нет.</p>
</template>
