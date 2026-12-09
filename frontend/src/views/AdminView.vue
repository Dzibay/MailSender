<script setup>
import { computed, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import AccessTab from '../components/admin/AccessTab.vue'
import ClientsTab from '../components/admin/ClientsTab.vue'
import DashboardTab from '../components/admin/DashboardTab.vue'
import PreflightTab from '../components/admin/PreflightTab.vue'
import TemplatesTab from '../components/admin/TemplatesTab.vue'
import TariffsTab from '../components/admin/TariffsTab.vue'
import DomainsTab from '../components/admin/DomainsTab.vue'
import ExitsTab from '../components/admin/ExitsTab.vue'
import FlowTab from '../components/admin/FlowTab.vue'
import InfraTab from '../components/admin/InfraTab.vue'
import QueuesTab from '../components/admin/QueuesTab.vue'
import ReputationTab from '../components/admin/ReputationTab.vue'
import MessagesTab from '../components/admin/MessagesTab.vue'
import StatsTab from '../components/admin/StatsTab.vue'
import SuppressionsTab from '../components/admin/SuppressionsTab.vue'
import WebhooksTab from '../components/admin/WebhooksTab.vue'
import AppShell from '../components/ui/AppShell.vue'
import Logo from '../components/ui/Logo.vue'
import { adminApi } from '../api/admin'
import { useAsync } from '../composables/useAsync'
import { useAdminSession } from '../composables/useSession'

const { isAdmin, setAdminSession, clearAdminSession } = useAdminSession()
const route = useRoute()
const router = useRouter()
const password = ref('')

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

// меню
const alertsCount = ref(0)
const GROUPS = [
  { title: '', items: [{ key: 'dashboard', label: 'Обзор', icon: 'home' }] },
  { title: 'Отправка', items: [
    { key: 'messages', label: 'Письма', icon: 'mail' },
    { key: 'templates', label: 'Шаблоны', icon: 'template' },
    { key: 'stats', label: 'Статистика', icon: 'chart' },
    { key: 'preflight', label: 'Проверка рассылок', icon: 'check' },
  ] },
  { title: 'Клиенты', items: [
    { key: 'clients', label: 'Клиенты', icon: 'users' },
    { key: 'tariffs', label: 'Тарифы', icon: 'tag' },
    { key: 'domains', label: 'Домены', icon: 'globe' },
    { key: 'access', label: 'Доступы', icon: 'key' },
    { key: 'suppressions', label: 'Подавления', icon: 'ban' },
    { key: 'webhooks', label: 'Вебхуки', icon: 'hook' },
  ] },
  { title: 'Инфраструктура', items: [
    { key: 'flow', label: 'Серверы и потоки', icon: 'flow' },
    { key: 'exits', label: 'Правила и блоки', icon: 'route' },
    { key: 'infra', label: 'IP и прогрев', icon: 'flame' },
    { key: 'queues', label: 'Очереди', icon: 'queue' },
    { key: 'reputation', label: 'Репутация', icon: 'shield' },
  ] },
  { title: 'Система', items: [
    { key: 'settings', label: 'Настройки', icon: 'settings' },
    { key: 'audit', label: 'Журнал действий', icon: 'list' },
  ] },
]
const groups = computed(() => GROUPS.map((g) => ({
  ...g, items: g.items.map((i) => (i.key === 'dashboard' ? { ...i, count: alertsCount.value || null } : i)),
})))
const KEYS = GROUPS.flatMap((g) => g.items.map((i) => i.key))
const TITLES = {
  messages: ['Письма', 'Журнал всех писем всех клиентов: статус, события, причина отказа.'],
  templates: ['Шаблоны', 'Шаблоны писем клиентов с версиями и предпросмотром.'],
  stats: ['Статистика', 'Доставка, отказы и жалобы по дням и почтовым сервисам.'],
  preflight: ['Проверка рассылок', 'Проверка крупных рассылок перед отправкой и автопауза.'],
  clients: ['Клиенты', 'Организации, их статус, баланс и лимиты.'],
  tariffs: ['Тарифы', 'Цены и пакеты писем.'],
  domains: ['Домены', 'Домены клиентов и их DNS-записи.'],
  access: ['Доступы', 'SMTP-логины и API-ключи клиентов.'],
  suppressions: ['Подавления', 'Адреса, на которые письма не отправляются.'],
  webhooks: ['Вебхуки', 'Уведомления клиентам о событиях писем.'],
  exits: ['Правила и блоки', 'Точные правила маршрутизации и временные блоки выходов.'],
  infra: ['IP и прогрев', 'Почтовые узлы, IP-адреса, потолки прогрева и внешние SMTP.'],
  queues: ['Очереди', 'Фоновые задачи и письма в очереди.'],
  reputation: ['Репутация', 'Чёрные списки, PTR, «Входящие или спам», Google Postmaster.'],
  settings: ['Настройки', 'Ключи интеграций и служебная почта.'],
  audit: ['Журнал действий', 'Кто, что и когда менял в админке.'],
}
const q = route.query.tab
const tab = ref(typeof q === 'string' && KEYS.includes(q) ? q : 'dashboard')
watch(tab, (t) => router.replace({ query: { ...route.query, tab: t === 'dashboard' ? undefined : t } }))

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

const clients = useAsync(() => adminApi.clients())
const audit = useAsync(() => adminApi.audit())
const action = useAsync((fn) => fn())
const notice = ref('')

// вкладки-компоненты грузят свои данные сами; некоторым нужен список клиентов
const loaders = {
  audit, domains: clients, access: clients, messages: clients, stats: clients, templates: clients,
  suppressions: clients, webhooks: clients, settings,
}
watch([isAdmin, tab], () => {
  notice.value = ''
  action.error.value = ''
  if (isAdmin.value) loaders[tab.value]?.run()
}, { immediate: true })
// счётчик тревог в меню — сразу после входа
watch(isAdmin, (v) => v && adminApi.dashboard().then((d) => { alertsCount.value = d.alerts.length }).catch(() => {}),
  { immediate: true })

const orgs = computed(() => clients.data.value || [])
const fmt = (d) => (d ? new Date(d).toLocaleString('ru-RU') : '—')
</script>

<template>
  <div v-if="!isAdmin" class="auth-page">
    <form class="card narrow" @submit.prevent="login">
      <div class="login-brand"><Logo :size="44" tile /><div><b>Почтарь</b><span class="muted small">Админка</span></div></div>
      <label v-if="!ticket">Пароль<input v-model="password" type="password" autocomplete="current-password" required /></label>
      <template v-else>
        <p class="muted">Код отправлен на почту администратора.</p>
        <label>Код<input v-model="loginCode" inputmode="numeric" autocomplete="one-time-code" required minlength="4" maxlength="20" /></label>
      </template>
      <p v-if="loginReq.error.value" class="error">{{ loginReq.error.value }}</p>
      <button class="btn" :disabled="loginReq.loading.value">Войти</button>
      <button v-if="ticket" type="button" class="link" @click="ticket = ''">Ввести пароль заново</button>
    </form>
  </div>

  <AppShell v-else v-model="tab" :groups="groups" subtitle="Админка" who="Администратор" @logout="clearAdminSession">
    <div v-if="TITLES[tab]" class="page-head">
      <div>
        <h1>{{ TITLES[tab][0] }}</h1>
        <p>{{ TITLES[tab][1] }}</p>
      </div>
    </div>
    <p v-if="action.error.value" class="error">{{ action.error.value }}</p>
    <p v-if="notice" class="notice small">{{ notice }}</p>

    <DashboardTab v-if="tab === 'dashboard'" @go="tab = $event" @alerts="alertsCount = $event" />
    <FlowTab v-if="tab === 'flow'" @go="tab = $event" />
    <ClientsTab v-if="tab === 'clients'" @changed="clients.run()" />
    <TariffsTab v-if="tab === 'tariffs'" />
    <PreflightTab v-if="tab === 'preflight'" />
    <TemplatesTab v-if="tab === 'templates'" :orgs="orgs" />
    <DomainsTab v-if="tab === 'domains'" :orgs="orgs" />
    <AccessTab v-if="tab === 'access'" :orgs="orgs" />
    <MessagesTab v-if="tab === 'messages'" :orgs="orgs" />
    <InfraTab v-if="tab === 'infra'" />
    <ExitsTab v-if="tab === 'exits'" />
    <QueuesTab v-if="tab === 'queues'" />
    <ReputationTab v-if="tab === 'reputation'" />
    <StatsTab v-if="tab === 'stats'" :orgs="orgs" />
    <SuppressionsTab v-if="tab === 'suppressions'" :orgs="orgs" />
    <WebhooksTab v-if="tab === 'webhooks'" :orgs="orgs" />

    <template v-if="tab === 'settings' && settings.data.value">
      <p :class="settings.data.value.mail_ready ? 'notice small' : 'notice warn small'">
        Служебная почта (коды, приглашения, сброс пароля):
        {{ settings.data.value.mail_ready ? 'настроена' : 'не настроена — укажите организацию и адрес, домен должен быть подтверждён' }}.
      </p>
      <form class="card settings" @submit.prevent="saveSettings">
        <label v-for="i in settings.data.value.items" :key="i.key">{{ i.label }}
          <input v-model="settingsForm[i.key]" :placeholder="i.key" />
        </label>
        <button class="btn" :disabled="action.loading.value">Сохранить</button>
      </form>
      <form class="card row wrap" @submit.prevent="testMail">
        <input v-model="testTo" type="email" placeholder="Куда прислать проверку" required class="grow" />
        <button class="btn ghost" :disabled="action.loading.value">Проверить служебную почту</button>
      </form>
    </template>

    <div v-if="tab === 'audit' && audit.data.value" class="table-wrap">
      <table>
        <tr><th>Когда</th><th>Действие</th><th>Объект</th><th>IP</th></tr>
        <tr v-for="r in audit.data.value" :key="r.id">
          <td class="small">{{ fmt(r.created_at) }}</td><td>{{ r.action }}</td><td>{{ r.target }}</td><td class="small">{{ r.ip }}</td>
        </tr>
      </table>
    </div>
  </AppShell>
</template>

<style scoped>
.login-brand { display: flex; align-items: center; gap: 12px; margin-bottom: 4px; }
.login-brand b { display: block; font-size: 20px; }
.settings { display: grid; grid-template-columns: repeat(auto-fill, minmax(280px, 1fr)); gap: 12px 16px; }
.settings > label { margin: 0; }
.settings > .btn { justify-self: start; grid-column: 1 / -1; }
</style>
