<script setup>
import { reactive, ref, watch } from 'vue'
import AccessTab from '../components/admin/AccessTab.vue'
import DomainsTab from '../components/admin/DomainsTab.vue'
import ExitsTab from '../components/admin/ExitsTab.vue'
import InfraTab from '../components/admin/InfraTab.vue'
import QueuesTab from '../components/admin/QueuesTab.vue'
import ReputationTab from '../components/admin/ReputationTab.vue'
import MessagesTab from '../components/admin/MessagesTab.vue'
import StatsTab from '../components/admin/StatsTab.vue'
import SuppressionsTab from '../components/admin/SuppressionsTab.vue'
import WebhooksTab from '../components/admin/WebhooksTab.vue'
import { adminApi } from '../api/admin'
import { useAsync } from '../composables/useAsync'
import { useAdminSession } from '../composables/useSession'

const { isAdmin, setAdminSession, clearAdminSession } = useAdminSession()
const password = ref('')
const tab = ref('overview')

// вход: пароль, затем (если задана почта админа) код из письма
const ticket = ref('')
const loginCode = ref('')
const loginReq = useAsync(() =>
  ticket.value ? adminApi.login2fa(ticket.value, loginCode.value) : adminApi.login(password.value))
async function login() {
  const res = await loginReq.run()
  if (res?.token) {
    setAdminSession(res.token)
    password.value = ''
    ticket.value = ''
    loginCode.value = ''
  } else if (res?.two_factor) {
    ticket.value = res.ticket
  }
}

// настройки платформы
const settings = useAsync(() => adminApi.settings())
const settingsForm = reactive({})
watch(() => settings.data.value, (d) => d && d.items.forEach((i) => { settingsForm[i.key] = i.value }))
async function saveSettings() {
  if (await action.run(() => adminApi.saveSettings({ ...settingsForm }))) {
    notice.value = 'Настройки сохранены.'
    settings.run()
  }
}
const testTo = ref('')
async function testMail() {
  const res = await action.run(() => adminApi.settingsTestMail(testTo.value))
  if (res) notice.value = res.ok ? 'Письмо отправлено.' : 'Не ушло: проверьте организацию, адрес отправителя и почтовый узел.'
}

const overview = useAsync(() => adminApi.overview())
const clients = useAsync(() => adminApi.clients())
const audit = useAsync(() => adminApi.audit())
const action = useAsync((fn) => fn())
const notice = ref('')

const newClient = reactive({ email: '', password: '', org_name: '' })
async function createClient() {
  if (await action.run(() => adminApi.createClient(newClient))) {
    Object.assign(newClient, { email: '', password: '', org_name: '' })
    clients.run()
  }
}
async function setStatus(org, status) {
  if (await action.run(() => adminApi.setClientStatus(org.id, status))) clients.run()
}
async function editLimit(org) {
  const v = prompt(`Лимит писем в сутки для «${org.name}» (0 — без лимита):`, org.daily_limit)
  if (v === null || !/^\d+$/.test(v.trim())) return
  if (await action.run(() => adminApi.setClientLimit(org.id, Number(v)))) clients.run()
}
async function telegramTest() {
  const res = await action.run(() => adminApi.telegramTest())
  if (res) notice.value = res.ok ? 'Сообщение отправлено.' : 'Не дошло: проверьте токен, релей и получателей.'
}

// вкладки-компоненты грузят свои данные сами; им нужен только список клиентов
const loaders = {
  overview, clients, audit, domains: clients, access: clients, messages: clients, stats: clients,
  suppressions: clients, webhooks: clients, settings,
}
watch([isAdmin, tab], () => isAdmin.value && loaders[tab.value]?.run(), { immediate: true })

const TABS = {
  overview: 'Обзор', stats: 'Статистика', clients: 'Клиенты', domains: 'Домены', access: 'Доступы',
  messages: 'Письма', suppressions: 'Подавления', webhooks: 'Вебхуки', infra: 'Серверы и IP',
  exits: 'Выходы', queues: 'Очереди', reputation: 'Репутация', audit: 'Журнал действий', settings: 'Настройки',
}
const fmt = (d) => (d ? new Date(d).toLocaleString('ru-RU') : '—')
</script>

<template>
  <form v-if="!isAdmin" class="card narrow" @submit.prevent="login">
    <h1>Админка</h1>
    <label v-if="!ticket">Пароль<input v-model="password" type="password" autocomplete="current-password" required /></label>
    <template v-else>
      <p class="muted">Код отправлен на почту администратора.</p>
      <label>Код<input v-model="loginCode" inputmode="numeric" autocomplete="one-time-code" required minlength="4" maxlength="20" /></label>
    </template>
    <p v-if="loginReq.error.value" class="error">{{ loginReq.error.value }}</p>
    <button class="btn" :disabled="loginReq.loading.value">Войти</button>
    <button v-if="ticket" type="button" class="link" @click="ticket = ''">Ввести пароль заново</button>
  </form>

  <section v-else>
    <div class="row between">
      <nav class="tabs">
        <button v-for="(label, key) in TABS" :key="key" :class="{ active: tab === key }" @click="tab = key">{{ label }}</button>
      </nav>
      <button class="link" @click="clearAdminSession">Выйти</button>
    </div>
    <p v-if="action.error.value" class="error">{{ action.error.value }}</p>
    <p v-if="notice" class="muted">{{ notice }}</p>

    <template v-if="tab === 'overview' && overview.data.value">
      <div class="grid">
        <div class="card stat"><b>{{ overview.data.value.organizations }}</b>клиентов</div>
        <div class="card stat"><b>{{ overview.data.value.users }}</b>пользователей</div>
        <div class="card stat"><b>{{ overview.data.value.open_alerts }}</b>открытых тревог</div>
      </div>
      <div class="row">
        <button class="btn ghost" @click="telegramTest">Тест Telegram</button>
        <button class="btn ghost" @click="action.run(adminApi.alertTest).then(overview.run)">Тестовая тревога</button>
      </div>
      <h2>Тревоги</h2>
      <p v-if="!overview.data.value.alerts.length" class="muted">Тревог нет.</p>
      <table v-else>
        <tr v-for="a in overview.data.value.alerts" :key="a.id">
          <td>{{ fmt(a.created_at) }}</td><td>{{ a.level }}</td><td>{{ a.kind }}</td><td>{{ a.text }}</td>
          <td>{{ a.sent_at ? 'отправлена' : 'в очереди' }}</td>
        </tr>
      </table>
      <h2>Очереди</h2>
      <p v-if="!overview.data.value.queues.length" class="muted">Очереди пусты.</p>
      <table v-else>
        <tr v-for="q in overview.data.value.queues" :key="q.kind + q.status">
          <td>{{ q.kind }}</td><td>{{ q.status }}</td><td>{{ q.count }}</td><td>с {{ fmt(q.oldest) }}</td>
        </tr>
      </table>
    </template>

    <template v-if="tab === 'clients'">
      <form class="card row wrap" @submit.prevent="createClient">
        <input v-model="newClient.org_name" placeholder="Название" required minlength="2" />
        <input v-model="newClient.email" type="email" placeholder="Почта владельца" required />
        <input v-model="newClient.password" type="text" placeholder="Пароль (от 10 символов)" required />
        <button class="btn" :disabled="action.loading.value">Добавить клиента</button>
      </form>
      <table v-if="clients.data.value">
        <tr><th>#</th><th>Название</th><th>Владелец</th><th>Статус</th><th>Лимит/сутки</th><th></th></tr>
        <tr v-for="c in clients.data.value" :key="c.id">
          <td>{{ c.id }}</td><td>{{ c.name }}</td><td>{{ c.owner_email }}</td><td>{{ c.status }}</td><td>{{ c.daily_limit }}</td>
          <td>
            <button v-if="c.status !== 'active'" class="link" @click="setStatus(c, 'active')">Включить</button>
            <button v-if="c.status === 'active'" class="link" @click="setStatus(c, 'paused')">Пауза</button>
            <button class="link" @click="editLimit(c)">Лимит</button>
          </td>
        </tr>
      </table>
    </template>

    <DomainsTab v-if="tab === 'domains'" :orgs="clients.data.value || []" />
    <AccessTab v-if="tab === 'access'" :orgs="clients.data.value || []" />
    <MessagesTab v-if="tab === 'messages'" :orgs="clients.data.value || []" />
    <InfraTab v-if="tab === 'infra'" />
    <ExitsTab v-if="tab === 'exits'" />
    <QueuesTab v-if="tab === 'queues'" />
    <ReputationTab v-if="tab === 'reputation'" />
    <StatsTab v-if="tab === 'stats'" :orgs="clients.data.value || []" />
    <SuppressionsTab v-if="tab === 'suppressions'" :orgs="clients.data.value || []" />
    <WebhooksTab v-if="tab === 'webhooks'" :orgs="clients.data.value || []" />

    <template v-if="tab === 'settings' && settings.data.value">
      <p :class="settings.data.value.mail_ready ? 'muted' : 'notice'">
        Служебная почта (коды, приглашения, сброс пароля):
        {{ settings.data.value.mail_ready ? 'настроена' : 'не настроена — укажите организацию и адрес, домен должен быть подтверждён' }}.
      </p>
      <form class="card" @submit.prevent="saveSettings">
        <label v-for="i in settings.data.value.items" :key="i.key">{{ i.label }}
          <input v-model="settingsForm[i.key]" :placeholder="i.key" />
        </label>
        <button class="btn" :disabled="action.loading.value">Сохранить</button>
      </form>
      <form class="card row wrap" @submit.prevent="testMail">
        <input v-model="testTo" type="email" placeholder="Куда прислать проверку" required />
        <button class="btn ghost" :disabled="action.loading.value">Проверить служебную почту</button>
      </form>
    </template>

    <table v-if="tab === 'audit' && audit.data.value">
      <tr><th>Когда</th><th>Действие</th><th>Объект</th><th>IP</th></tr>
      <tr v-for="r in audit.data.value" :key="r.id">
        <td>{{ fmt(r.created_at) }}</td><td>{{ r.action }}</td><td>{{ r.target }}</td><td>{{ r.ip }}</td>
      </tr>
    </table>
  </section>
</template>
