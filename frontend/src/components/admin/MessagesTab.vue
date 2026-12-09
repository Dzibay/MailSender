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

const filters = reactive({ org_id: '', q: '', status: '' })
const rows = ref([])
const hasMore = ref(false)
const list = useAsync((params) => props.api.messages(params))
const detail = useAsync((id) => props.api.message(id))

async function search(more = false) {
  const before = more && rows.value.length ? rows.value[rows.value.length - 1].id : ''
  const res = await list.run({ ...filters, before_id: before })
  if (!res) return
  rows.value = more ? [...rows.value, ...res] : res
  hasMore.value = res.length === 100
}
onMounted(() => search())

const STATUS = { scheduled: 'запланировано', queued: 'в очереди', deferred: 'отложено', delivered: 'доставлено', bounced: 'отказ', failed: 'не отправлено' }
const EVENT = {
  accepted: 'принято', injected: 'передано в MTA', received: 'принято MTA', delivered: 'доставлено',
  deferred: 'отложено', bounced: 'отказ', failed: 'не отправлено',
}
const fmt = (d) => (d ? new Date(d).toLocaleString('ru-RU') : '—')
</script>

<template>
  <form class="card row wrap" @submit.prevent="search()">
    <select v-if="!props.scoped" v-model="filters.org_id">
      <option value="">Все клиенты</option>
      <option v-for="o in props.orgs" :key="o.id" :value="o.id">{{ o.name }}</option>
    </select>
    <select v-model="filters.status">
      <option value="">Любой статус</option>
      <option v-for="(label, key) in STATUS" :key="key" :value="key">{{ label }}</option>
    </select>
    <input v-model="filters.q" placeholder="Почта получателя, msg_…, тема или тег" class="grow" />
    <button class="btn" :disabled="list.loading.value">Найти</button>
  </form>
  <p v-if="list.error.value" class="error">{{ list.error.value }}</p>

  <div v-if="detail.data.value" class="card">
    <div class="row between">
      <h2>{{ detail.data.value.subject }}</h2>
      <button class="link" @click="detail.data.value = null">Закрыть</button>
    </div>
    <p class="small">
      <code>{{ detail.data.value.public_id }}</code> · {{ detail.data.value.org_name }} · {{ detail.data.value.stream }} ·
      {{ detail.data.value.source }}<br />
      {{ detail.data.value.from_email }} → <b>{{ detail.data.value.to_email }}</b><br />
      <span class="badge" :class="detail.data.value.status">{{ STATUS[detail.data.value.status] }}</span>
      <span class="muted"> попыток: {{ detail.data.value.attempts }}, выход: {{ detail.data.value.egress || '—' }}</span>
    </p>
    <p v-if="detail.data.value.tags?.length" class="small muted">Теги: {{ detail.data.value.tags.join(', ') }}</p>
    <table>
      <tr><th>Когда</th><th>Событие</th><th>Ответ сервера</th><th>Выход</th></tr>
      <tr v-for="(e, i) in detail.data.value.events" :key="i">
        <td class="small">{{ fmt(e.occurred_at) }}</td>
        <td>{{ EVENT[e.type] || e.type }}</td>
        <td class="small"><code v-if="e.response || e.smtp_code" class="wrap">{{ e.response || e.smtp_code }}</code><div class="muted">{{ e.peer }}</div></td>
        <td class="small">{{ e.egress }}</td>
      </tr>
    </table>
  </div>

  <table v-if="rows.length">
    <tr><th>Когда</th><th v-if="!props.scoped">Клиент</th><th>Кому</th><th>Тема</th><th>Поток</th><th>Статус</th></tr>
    <tr v-for="m in rows" :key="m.id" class="clickable" @click="detail.run(m.public_id)">
      <td class="small">{{ fmt(m.created_at) }}</td>
      <td v-if="!props.scoped">{{ m.org_name }}</td>
      <td>{{ m.to_email }}</td>
      <td>{{ m.subject }}</td>
      <td class="small">{{ m.stream }} · {{ m.source }}</td>
      <td><span class="badge" :class="m.status">{{ STATUS[m.status] || m.status }}</span></td>
    </tr>
  </table>
  <p v-else-if="list.data.value" class="muted">Писем не найдено.</p>
  <button v-if="hasMore" class="btn ghost" :disabled="list.loading.value" @click="search(true)">Показать ещё</button>
</template>
