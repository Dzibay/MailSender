<script setup>
import { onMounted, reactive, ref } from 'vue'
import { adminApi } from '../../api/admin'
import { useAsync } from '../../composables/useAsync'

const props = defineProps({ orgs: { type: Array, default: () => [] } })

const list = useAsync(() => adminApi.domains())
const detail = useAsync((id) => adminApi.domain(id))
const action = useAsync((fn) => fn())
const notice = ref('')

const form = reactive({ org_id: '', domain: '' })
const test = reactive({ to: '', stream: 'transactional' })

onMounted(list.run)

async function create() {
  const res = await action.run(() => adminApi.createDomain(Number(form.org_id), form.domain))
  if (res) {
    form.domain = ''
    await list.run()
    detail.run(res.id)
  }
}
async function check(id) {
  notice.value = ''
  if (await action.run(() => adminApi.checkDomain(id))) {
    await Promise.all([list.run(), detail.run(id)])
    notice.value = detail.data.value?.status === 'verified' ? 'Домен подтверждён.' : 'Записи пока не найдены — DNS обновляется до нескольких часов.'
  }
}
async function manual(d, value) {
  if (await action.run(() => adminApi.setDomainManual(d.id, value))) await Promise.all([list.run(), detail.run(d.id)])
}
async function remove(d) {
  if (!confirm(`Удалить домен ${d.domain}? DKIM-ключ будет потерян, письма с него перестанут уходить.`)) return
  if (await action.run(() => adminApi.deleteDomain(d.id))) {
    detail.data.value = null
    list.run()
  }
}
async function sendTest(d) {
  notice.value = ''
  const res = await action.run(() => adminApi.testSend(d.id, test.to, test.stream))
  if (res) notice.value = `Письмо ${res.id} поставлено в отправку. Статус — во вкладке «Письма».`
}
const copy = (text) => navigator.clipboard?.writeText(text)

const STATUS = { pending: 'ждёт DNS', verified: 'подтверждён', failed: 'ошибка DNS' }
const CHECK = { dkim: 'DKIM', return_path: 'Return-Path', dmarc: 'DMARC', spf: 'SPF' }
const fmt = (d) => (d ? new Date(d).toLocaleString('ru-RU') : '—')
</script>

<template>
  <form class="card row wrap" @submit.prevent="create">
    <select v-model="form.org_id" required>
      <option value="" disabled>Клиент</option>
      <option v-for="o in props.orgs" :key="o.id" :value="o.id">{{ o.name }}</option>
    </select>
    <input v-model="form.domain" placeholder="brand.ru" required minlength="4" />
    <button class="btn" :disabled="action.loading.value">Добавить домен</button>
  </form>
  <p v-if="action.error.value" class="error">{{ action.error.value }}</p>
  <p v-if="notice" class="muted">{{ notice }}</p>

  <table v-if="list.data.value?.length">
    <tr><th>Домен</th><th>Клиент</th><th>Статус</th><th>Проверки</th><th>Проверен</th></tr>
    <tr v-for="d in list.data.value" :key="d.id" class="clickable" @click="detail.run(d.id)">
      <td><b>{{ d.domain }}</b></td>
      <td>{{ d.org_name }}</td>
      <td><span class="badge" :class="d.status">{{ STATUS[d.status] }}</span><span v-if="d.manual_verified" class="muted"> (вручную)</span></td>
      <td>
        <span v-for="(c, k) in d.checks" :key="k" class="check" :class="{ ok: c.ok }">{{ CHECK[k] || k }}</span>
      </td>
      <td>{{ fmt(d.checked_at) }}</td>
    </tr>
  </table>
  <p v-else-if="list.data.value" class="muted">Доменов пока нет.</p>

  <div v-if="detail.data.value" class="card">
    <div class="row between">
      <h2>{{ detail.data.value.domain }} <span class="badge" :class="detail.data.value.status">{{ STATUS[detail.data.value.status] }}</span></h2>
      <div class="row">
        <button class="btn ghost" :disabled="action.loading.value" @click="check(detail.data.value.id)">Проверить DNS</button>
        <button class="link danger" @click="remove(detail.data.value)">Удалить</button>
      </div>
    </div>
    <p class="muted">Эти записи клиент добавляет у своего регистратора. Подтверждение = DKIM + Return-Path.</p>
    <table>
      <tr><th>Тип</th><th>Имя</th><th>Значение</th><th></th></tr>
      <tr v-for="r in detail.data.value.records" :key="r.kind">
        <td>{{ r.type }}<span v-if="!r.required" class="muted"> (желательно)</span></td>
        <td><code>{{ r.host }}</code></td>
        <td><code class="wrap">{{ r.value }}</code><div v-if="r.hint" class="muted small">{{ r.hint }}</div></td>
        <td><button class="link" @click="copy(r.value)">Копировать</button></td>
      </tr>
    </table>
    <p v-for="(c, k) in detail.data.value.checks" :key="k" class="small">
      <span class="check" :class="{ ok: c.ok }">{{ CHECK[k] || k }}</span>
      <span class="muted">{{ c.found?.length ? 'найдено: ' + c.found.join(' | ') : 'не найдено' }}</span>
      <span v-if="c.hint" class="error"> {{ c.hint }}</span>
    </p>
    <div class="row wrap">
      <label class="inline">
        <input type="checkbox" :checked="detail.data.value.manual_verified" @change="manual(detail.data.value, $event.target.checked)" />
        Считать подтверждённым вручную (DNS проверен иначе)
      </label>
    </div>
    <h2>Тестовое письмо</h2>
    <form class="row wrap" @submit.prevent="sendTest(detail.data.value)">
      <input v-model="test.to" type="email" placeholder="куда@mail.ru" required />
      <select v-model="test.stream">
        <option value="transactional">transactional</option>
        <option value="bulk">bulk</option>
      </select>
      <button class="btn" :disabled="action.loading.value || detail.data.value.status !== 'verified'">Отправить</button>
    </form>
  </div>
</template>
