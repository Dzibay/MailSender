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

const list = useAsync(() => props.api.access())
const action = useAsync((fn) => fn())
const form = reactive({ org_id: '', kind: 'smtp', name: '', stream: 'transactional', domains: '' })
const secret = ref(null) // показываем один раз сразу после создания

onMounted(list.run)

async function create() {
  const payload = {
    org_id: Number(form.org_id), kind: form.kind, name: form.name, stream: form.stream,
    allowed_domains: form.domains.split(/[\s,]+/).filter(Boolean),
  }
  const res = await action.run(() => props.api.createAccess(payload))
  if (res) {
    secret.value = { kind: form.kind, ...res }
    form.name = ''
    form.domains = ''
    list.run()
  }
}
async function toggleSmtp(c) {
  if (await action.run(() => props.api.setSmtpDisabled(c.id, !c.disabled_at))) list.run()
}
async function revoke(k) {
  if (!confirm(`Отозвать ключ ${k.prefix}? Отправка с ним сразу перестанет работать.`)) return
  if (await action.run(() => props.api.revokeApiKey(k.id))) list.run()
}
const copy = (text) => navigator.clipboard?.writeText(text)
const fmt = (d) => (d ? new Date(d).toLocaleString('ru-RU') : '—')
const domainsText = (arr) => (arr?.length ? arr.join(', ') : 'все домены клиента')
</script>

<template>
  <form class="card row wrap" @submit.prevent="create">
    <select v-if="!props.scoped" v-model="form.org_id" required>
      <option value="" disabled>Клиент</option>
      <option v-for="o in props.orgs" :key="o.id" :value="o.id">{{ o.name }}</option>
    </select>
    <select v-model="form.kind">
      <option value="smtp">SMTP-учётка</option>
      <option value="api">API-ключ</option>
    </select>
    <select v-model="form.stream">
      <option value="transactional">transactional</option>
      <option value="bulk">bulk</option>
    </select>
    <input v-model="form.name" placeholder="Название (бренд, сервис)" maxlength="120" />
    <input v-model="form.domains" placeholder="Домены через запятую (пусто — все)" />
    <button class="btn" :disabled="action.loading.value">Создать</button>
  </form>
  <p v-if="action.error.value" class="error">{{ action.error.value }}</p>

  <div v-if="secret" class="card notice">
    <b>Сохраните сейчас — больше показать не сможем.</b>
    <template v-if="secret.kind === 'smtp'">
      <p>Сервер: <code>smtp.pochtar.org</code>, порт 587 (STARTTLS)</p>
      <p>Логин: <code>{{ secret.username }}</code> <button class="link" @click="copy(secret.username)">Копировать</button></p>
      <p>Пароль: <code>{{ secret.password }}</code> <button class="link" @click="copy(secret.password)">Копировать</button></p>
    </template>
    <p v-else>Ключ: <code class="wrap">{{ secret.key }}</code> <button class="link" @click="copy(secret.key)">Копировать</button></p>
    <button class="link" @click="secret = null">Я сохранил, скрыть</button>
  </div>

  <template v-if="list.data.value">
    <h2>SMTP-учётки</h2>
    <p v-if="!list.data.value.smtp.length" class="muted">Нет учёток.</p>
    <table v-else>
      <tr><th v-if="!props.scoped">Клиент</th><th>Название</th><th>Логин</th><th>Поток</th><th>Домены</th><th>Последний вход</th><th></th></tr>
      <tr v-for="c in list.data.value.smtp" :key="c.id" :class="{ off: c.disabled_at }">
        <td v-if="!props.scoped">{{ c.org_name }}</td><td>{{ c.name }}</td><td><code>{{ c.username }}</code></td><td>{{ c.stream }}</td>
        <td class="small">{{ domainsText(c.allowed_domains) }}</td>
        <td class="small">{{ fmt(c.last_used_at) }}<div class="muted">{{ c.last_ip }}</div></td>
        <td><button class="link" @click="toggleSmtp(c)">{{ c.disabled_at ? 'Включить' : 'Выключить' }}</button></td>
      </tr>
    </table>

    <h2>API-ключи</h2>
    <p v-if="!list.data.value.api.length" class="muted">Нет ключей.</p>
    <table v-else>
      <tr><th v-if="!props.scoped">Клиент</th><th>Название</th><th>Ключ</th><th>Поток</th><th>Права</th><th>Домены</th><th>Использован</th><th></th></tr>
      <tr v-for="k in list.data.value.api" :key="k.id" :class="{ off: k.revoked_at }">
        <td v-if="!props.scoped">{{ k.org_name }}</td><td>{{ k.name }}</td><td><code>pch_{{ k.prefix }}_…</code></td><td>{{ k.stream }}</td>
        <td class="small">{{ k.scopes?.join(', ') }}</td>
        <td class="small">{{ domainsText(k.allowed_domains) }}</td>
        <td class="small">{{ fmt(k.last_used_at) }}<div class="muted">{{ k.last_ip }}</div></td>
        <td>
          <span v-if="k.revoked_at" class="muted">отозван</span>
          <button v-else class="link danger" @click="revoke(k)">Отозвать</button>
        </td>
      </tr>
    </table>
  </template>
</template>
