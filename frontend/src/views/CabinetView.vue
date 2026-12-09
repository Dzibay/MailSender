<script setup>
import { computed, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import AccessTab from '../components/admin/AccessTab.vue'
import DomainsTab from '../components/admin/DomainsTab.vue'
import MessagesTab from '../components/admin/MessagesTab.vue'
import StatsTab from '../components/admin/StatsTab.vue'
import SuppressionsTab from '../components/admin/SuppressionsTab.vue'
import WebhooksTab from '../components/admin/WebhooksTab.vue'
import MembersTab from '../components/cabinet/MembersTab.vue'
import SecurityTab from '../components/cabinet/SecurityTab.vue'
import BillingTab from '../components/cabinet/BillingTab.vue'
import PreflightTab from '../components/admin/PreflightTab.vue'
import TemplatesTab from '../components/admin/TemplatesTab.vue'
import OverviewTab from '../components/cabinet/OverviewTab.vue'
import AppShell from '../components/ui/AppShell.vue'
import { orgApi, webApi } from '../api/web'
import { useAsync } from '../composables/useAsync'
import { clearSession } from '../composables/useSession'

const route = useRoute()
const router = useRouter()
const { data: me, loading, error, run } = useAsync(() => webApi.me())
onMounted(run)

const STATUS = { review: 'на проверке', active: 'активна', paused: 'на паузе', blocked: 'заблокирована' }
const ROLES = { owner: 'владелец', admin: 'администратор', developer: 'разработчик', viewer: 'наблюдатель' }
const LEVEL = { viewer: 0, developer: 1, admin: 2, owner: 3 }

const orgId = ref(Number(route.query.org) || 0)
const org = computed(() => me.value?.organizations.find((o) => o.id === orgId.value) || me.value?.organizations[0])
watch(org, (o) => { if (o) orgId.value = o.id })
const api = computed(() => (org.value ? orgApi(org.value.id) : null))
const level = computed(() => LEVEL[org.value?.role] ?? 0)

// min — минимальная роль; ключи и вебхуки наблюдатель не видит; -1 — доступно и без организации
const GROUPS = [
  { title: '', items: [{ key: 'overview', label: 'Обзор', icon: 'home', min: 0 }] },
  { title: 'Отправка', items: [
    { key: 'messages', label: 'Письма', icon: 'mail', min: 0 },
    { key: 'templates', label: 'Шаблоны', icon: 'template', min: 0 },
    { key: 'stats', label: 'Статистика', icon: 'chart', min: 0 },
    { key: 'preflight', label: 'Проверка писем', icon: 'check', min: 0 },
  ] },
  { title: 'Настройка', items: [
    { key: 'domains', label: 'Домены', icon: 'globe', min: 0 },
    { key: 'access', label: 'Ключи и SMTP', icon: 'key', min: 1 },
    { key: 'webhooks', label: 'Вебхуки', icon: 'hook', min: 1 },
    { key: 'suppressions', label: 'Подавления', icon: 'ban', min: 0 },
  ] },
  { title: 'Аккаунт', items: [
    { key: 'billing', label: 'Баланс', icon: 'wallet', min: 0 },
    { key: 'members', label: 'Команда', icon: 'team', min: 0 },
    { key: 'security', label: 'Безопасность', icon: 'lock', min: -1 },
  ] },
]
const allowed = (t) => t.min < 0 || (org.value && level.value >= t.min)
const groups = computed(() => GROUPS.map((g) => ({ ...g, items: g.items.filter(allowed) })).filter((g) => g.items.length))
const keys = computed(() => groups.value.flatMap((g) => g.items.map((i) => i.key)))
const TITLES = {
  messages: ['Письма', 'Журнал каждого письма: кому, когда, что ответил сервер получателя.'],
  templates: ['Шаблоны', 'Тема и текст письма с переменными, версии и предпросмотр.'],
  stats: ['Статистика', 'Доставка, отказы и жалобы по дням и по почтовым сервисам.'],
  preflight: ['Проверка писем', 'Проверьте письмо перед рассылкой: ссылки, вёрстка, признаки спама.'],
  domains: ['Домены', 'С каких доменов вы отправляете письма. Здесь же DNS-записи и тестовое письмо.'],
  access: ['Ключи и SMTP', 'Доступы для вашего сайта или сервиса: HTTP API или SMTP.'],
  webhooks: ['Вебхуки', 'Мы сообщим вашему серверу о доставке, отказе, жалобе или отписке.'],
  suppressions: ['Подавления', 'Адреса, на которые письма не отправляются: отказы, жалобы, отписки.'],
  billing: ['Баланс', 'Пополнение, тариф и история списаний.'],
  members: ['Команда', 'Кто ещё работает в этой организации и с какими правами.'],
  security: ['Безопасность', 'Пароль и вход по коду из письма.'],
}
const tab = ref(route.query.pay ? 'billing' : (typeof route.query.tab === 'string' ? route.query.tab : 'overview'))
watch(keys, (list) => { if (list.length && !list.includes(tab.value)) tab.value = list[0] })
watch(tab, (t) => router.replace({ query: { ...route.query, tab: t, pay: undefined } }))

// подтверждение почты
const verify = useAsync((fn) => fn())
const code = ref('')
const codeSent = ref(false)
async function sendVerify() {
  if (await verify.run(() => webApi.sendVerify())) codeSent.value = true
}
async function confirmEmail() {
  if (await verify.run(() => webApi.verify(code.value))) run()
}

function logout() {
  clearSession()
  router.push('/login')
}
</script>

<template>
  <AppShell v-model="tab" :groups="groups" subtitle="Кабинет" :who="me?.email" @logout="logout">
    <template v-if="me && me.organizations.length > 1" #extra>
      <select v-model="orgId" aria-label="Организация">
        <option v-for="o in me.organizations" :key="o.id" :value="o.id">{{ o.name }}</option>
      </select>
    </template>
    <template v-if="org" #foot>
      <div class="small">«{{ org.name }}» · {{ ROLES[org.role] || org.role }}</div>
      <div class="small" :class="org.status === 'active' ? '' : 'danger'">{{ STATUS[org.status] || org.status }} · до {{ org.daily_limit }} писем в сутки</div>
    </template>

    <p v-if="loading && !me" class="muted">Загрузка…</p>
    <p v-if="error" class="error">{{ error }}</p>

    <template v-if="me">
      <div v-if="!me.email_verified" class="notice">
        <p><b>Подтвердите почту</b> — без этого нельзя добавлять домены, ключи и приглашать коллег.</p>
        <p v-if="!me.mail_ready" class="muted">Почта платформы ещё настраивается — напишите нам, подтвердим вручную.</p>
        <form v-else class="row wrap" @submit.prevent="confirmEmail">
          <button v-if="!codeSent" type="button" class="btn" :disabled="verify.loading.value" @click="sendVerify">Прислать код</button>
          <template v-else>
            <input v-model="code" inputmode="numeric" placeholder="Код из письма" required minlength="4" maxlength="20" />
            <button class="btn" :disabled="verify.loading.value">Подтвердить</button>
            <button type="button" class="link" @click="sendVerify">Прислать ещё раз</button>
          </template>
        </form>
        <p v-if="verify.error.value" class="error">{{ verify.error.value }}</p>
      </div>
      <div v-if="org && org.status !== 'active'" class="notice warn">
        Организация {{ STATUS[org.status] || org.status }} — письма сейчас не отправляются. Если это неожиданно, напишите нам.
      </div>
      <div v-if="!org" class="card empty"><b>Вы пока не состоите ни в одной организации</b>Попросите коллегу прислать приглашение.</div>

      <div v-if="TITLES[tab]" class="page-head">
        <div><h1>{{ TITLES[tab][0] }}</h1><p>{{ TITLES[tab][1] }}</p></div>
      </div>

      <div v-if="api" :key="org.id">
        <OverviewTab v-if="tab === 'overview'" :api="api" :me="me" :org="org" :level="level" @go="tab = $event" />
        <DomainsTab v-if="tab === 'domains'" :api="api" scoped :readonly="level < 1" />
        <StatsTab v-if="tab === 'stats'" :api="api" scoped />
        <MessagesTab v-if="tab === 'messages'" :api="api" scoped />
        <AccessTab v-if="tab === 'access'" :api="api" scoped />
        <WebhooksTab v-if="tab === 'webhooks'" :api="api" scoped />
        <SuppressionsTab v-if="tab === 'suppressions'" :api="api" scoped :readonly="level < 1" />
        <TemplatesTab v-if="tab === 'templates'" :api="api" scoped :readonly="level < 1" />
        <PreflightTab v-if="tab === 'preflight'" :api="api" scoped :readonly="level < 1" />
        <BillingTab v-if="tab === 'billing'" :api="api" :can-pay="level >= 2" />
        <MembersTab v-if="tab === 'members'" :api="api" :role="org.role" :my-id="me.id" @left="orgId = 0; run()" />
      </div>
      <SecurityTab v-if="tab === 'security'" :me="me" @changed="run" />
    </template>
  </AppShell>
</template>
