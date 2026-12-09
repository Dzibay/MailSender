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

const list = useAsync(() => props.api.domains())
const detail = useAsync((id) => props.api.domain(id))
const action = useAsync((fn) => fn())
const notice = ref('')

const form = reactive({ org_id: '', domain: '' })
const test = reactive({ to: '', stream: 'transactional' })

onMounted(list.run)

async function create() {
  const res = await action.run(() => props.api.createDomain(Number(form.org_id), form.domain))
  if (res) {
    form.domain = ''
    await list.run()
    detail.run(res.id)
  }
}
async function check(id) {
  notice.value = ''
  if (await action.run(() => props.api.checkDomain(id))) {
    await Promise.all([list.run(), detail.run(id)])
    notice.value = detail.data.value?.status === 'verified' ? 'Домен подтверждён.' : 'Записи пока не найдены — DNS обновляется до нескольких часов.'
  }
}
async function manual(d, value) {
  if (await action.run(() => props.api.setDomainManual(d.id, value))) await Promise.all([list.run(), detail.run(d.id)])
}
async function remove(d) {
  if (!confirm(`Удалить домен ${d.domain}? DKIM-ключ будет потерян, письма с него перестанут уходить.`)) return
  if (await action.run(() => props.api.deleteDomain(d.id))) {
    detail.data.value = null
    list.run()
  }
}
async function sendTest(d) {
  notice.value = ''
  const res = await action.run(() => props.api.testSend(d.id, test.to, test.stream))
  if (res) notice.value = `Письмо ${res.id} поставлено в отправку. Статус — во вкладке «Письма».`
}
const copy = (text) => navigator.clipboard?.writeText(text)

const STATUS = { pending: 'ждёт DNS', verified: 'подтверждён', failed: 'ошибка DNS' }
const CHECK = { dkim: 'DKIM', return_path: 'Return-Path', dmarc: 'DMARC', spf: 'SPF' }
const fmt = (d) => (d ? new Date(d).toLocaleString('ru-RU') : '—')
</script>

<template>
  <form v-if="!props.readonly" class="card row wrap" @submit.prevent="create">
    <select v-if="!props.scoped" v-model="form.org_id" required>
      <option value="" disabled>Клиент</option>
      <option v-for="o in props.orgs" :key="o.id" :value="o.id">{{ o.name }}</option>
    </select>
    <input v-model="form.domain" placeholder="brand.ru" required minlength="4" />
    <button class="btn" :disabled="action.loading.value">Добавить домен</button>
  </form>
  <p v-if="action.error.value" class="error">{{ action.error.value }}</p>
  <p v-if="notice" class="muted">{{ notice }}</p>

  <table v-if="list.data.value?.length">
    <tr><th>Домен</th><th v-if="!props.scoped">Клиент</th><th>Статус</th><th>Проверки</th><th>Проверен</th></tr>
    <tr v-for="d in list.data.value" :key="d.id" class="clickable" @click="detail.run(d.id)">
      <td><b>{{ d.domain }}</b></td>
      <td v-if="!props.scoped">{{ d.org_name }}</td>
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
      <div v-if="!props.readonly" class="row">
        <button class="btn ghost" :disabled="action.loading.value" @click="check(detail.data.value.id)">Проверить DNS</button>
        <button class="link danger" @click="remove(detail.data.value)">Удалить</button>
      </div>
    </div>
    <p v-if="!props.scoped" class="muted">Эти записи клиент добавляет у своего регистратора. Подтверждение = DKIM + Return-Path.</p>
    <ol v-else class="small steps">
      <li>Откройте DNS-настройки домена там, где он куплен или обслуживается (REG.RU, Timeweb, Cloudflare, Яндекс 360 …).</li>
      <li>Добавьте записи из таблицы. Имя без домена: если панель сама дописывает домен, вводите только часть до него.</li>
      <li>Нажмите «Проверить DNS». Обычно записи видны через 5–30 минут, иногда до суток.</li>
      <li>Обязательны DKIM и Return-Path — без них отправка не включится. DMARC и SPF желательны: без них Gmail и Mail.ru чаще кладут в спам.</li>
    </ol>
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
    <div v-if="!props.scoped" class="row wrap">
      <label class="inline">
        <input type="checkbox" :checked="detail.data.value.manual_verified" @change="manual(detail.data.value, $event.target.checked)" />
        Считать подтверждённым вручную (DNS проверен иначе)
      </label>
    </div>
    <h2 v-if="!props.readonly">Тестовое письмо</h2>
    <form v-if="!props.readonly" class="row wrap" @submit.prevent="sendTest(detail.data.value)">
      <input v-model="test.to" type="email" placeholder="куда@mail.ru" required />
      <select v-model="test.stream">
        <option value="transactional">transactional</option>
        <option value="bulk">bulk</option>
      </select>
      <button class="btn" :disabled="action.loading.value || detail.data.value.status !== 'verified'">Отправить</button>
    </form>
  </div>
</template>
