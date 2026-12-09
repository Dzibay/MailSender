<script setup>
import { onMounted, reactive, ref } from 'vue'
import { adminApi, downloadSuppressions } from '../../api/admin'
import { useAsync } from '../../composables/useAsync'

const props = defineProps({ orgs: { type: Array, default: () => [] } })

const filters = reactive({ org_id: '', q: '', reason: '' })
const rows = ref([])
const hasMore = ref(false)
const list = useAsync((params) => adminApi.suppressions(params))
const action = useAsync((fn) => fn())
const notice = ref('')

async function search(more = false) {
  const before = more && rows.value.length ? rows.value[rows.value.length - 1].id : ''
  const res = await list.run({ ...filters, before_id: before })
  if (!res) return
  rows.value = more ? [...rows.value, ...res] : res
  hasMore.value = res.length === 100
}
onMounted(() => search())

const form = reactive({ org_id: '', email: '', scope: 'all', bulk: '' })
async function add() {
  notice.value = ''
  if (form.bulk.trim()) {
    const res = await action.run(() => adminApi.importSuppressions({ org_id: form.org_id, content: form.bulk, scope: form.scope }))
    if (res) notice.value = `Добавлено ${res.added}, пропущено ${res.skipped} (уже были или некорректные).`
  } else {
    const res = await action.run(() => adminApi.addSuppression({ org_id: form.org_id, email: form.email, scope: form.scope }))
    if (res) notice.value = res.created ? `${res.email} добавлен.` : `${res.email} уже был в списке.`
  }
  if (!action.error.value) {
    Object.assign(form, { email: '', bulk: '' })
    search()
  }
}
async function onFile(e) {
  const file = e.target.files?.[0]
  if (file) form.bulk = await file.text()
}
async function remove(r) {
  if (!confirm(`Убрать ${r.email} из списка? Письма на этот адрес снова будут уходить.`)) return
  if (await action.run(() => adminApi.deleteSuppression(r.id))) rows.value = rows.value.filter((x) => x.id !== r.id)
}
async function exportCsv() {
  await action.run(() => downloadSuppressions(filters.org_id))
}

const REASON = {
  hard_bounce: 'адрес не существует', complaint: 'жалоба на спам', unsubscribe: 'отписка',
  manual: 'вручную', import: 'импорт',
}
const SCOPE = { all: 'все письма', bulk: 'только рассылки' }
const fmt = (d) => (d ? new Date(d).toLocaleString('ru-RU') : '—')
</script>

<template>
  <p class="muted small">
    На подавленные адреса письма не уходят. «Все письма» — адрес не существует, «только рассылки» — отписка или жалоба
    (служебные письма вроде чеков и паролей продолжают уходить).
  </p>

  <form class="card" @submit.prevent="add">
    <div class="row wrap">
      <select v-model="form.org_id" required>
        <option value="" disabled>Клиент</option>
        <option v-for="o in props.orgs" :key="o.id" :value="o.id">{{ o.name }}</option>
      </select>
      <input v-if="!form.bulk" v-model="form.email" type="email" placeholder="Адрес почты" required />
      <select v-model="form.scope">
        <option value="all">Не слать ничего</option>
        <option value="bulk">Не слать рассылки</option>
      </select>
      <button class="btn" :disabled="action.loading.value">{{ form.bulk ? 'Импортировать' : 'Добавить' }}</button>
    </div>
    <details>
      <summary class="small">Список или CSV-файл</summary>
      <textarea v-model="form.bulk" rows="4" placeholder="По адресу в строке или CSV (берём колонку с @)"></textarea>
      <input type="file" accept=".csv,.txt" @change="onFile" />
    </details>
  </form>
  <p v-if="action.error.value" class="error">{{ action.error.value }}</p>
  <p v-if="notice" class="muted">{{ notice }}</p>

  <form class="card row wrap" @submit.prevent="search()">
    <select v-model="filters.org_id">
      <option value="">Все клиенты</option>
      <option v-for="o in props.orgs" :key="o.id" :value="o.id">{{ o.name }}</option>
    </select>
    <select v-model="filters.reason">
      <option value="">Любая причина</option>
      <option v-for="(label, key) in REASON" :key="key" :value="key">{{ label }}</option>
    </select>
    <input v-model="filters.q" placeholder="Часть адреса" class="grow" />
    <button class="btn" :disabled="list.loading.value">Найти</button>
    <button v-if="filters.org_id" type="button" class="btn ghost" @click="exportCsv">Скачать CSV</button>
  </form>
  <p v-if="list.error.value" class="error">{{ list.error.value }}</p>

  <table v-if="rows.length">
    <tr><th>Когда</th><th>Клиент</th><th>Адрес</th><th>Что не шлём</th><th>Причина</th><th></th></tr>
    <tr v-for="r in rows" :key="r.id">
      <td class="small">{{ fmt(r.created_at) }}</td>
      <td>{{ r.org_name }}</td>
      <td>{{ r.email }}</td>
      <td class="small">{{ SCOPE[r.scope] }}</td>
      <td class="small">{{ REASON[r.reason] || r.reason }}<div v-if="r.details" class="muted">{{ r.details }}</div></td>
      <td><button class="link" @click="remove(r)">Убрать</button></td>
    </tr>
  </table>
  <p v-else-if="list.data.value" class="muted">Список пуст.</p>
  <button v-if="hasMore" class="btn ghost" :disabled="list.loading.value" @click="search(true)">Показать ещё</button>
</template>
