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

// min — минимальная роль; ключи и вебхуки наблюдатель не видит
const ALL_TABS = [
  { key: 'domains', label: 'Домены', min: 0 },
  { key: 'stats', label: 'Статистика', min: 0 },
  { key: 'messages', label: 'Письма', min: 0 },
  { key: 'access', label: 'Ключи и SMTP', min: 1 },
  { key: 'webhooks', label: 'Вебхуки', min: 1 },
  { key: 'suppressions', label: 'Подавления', min: 0 },
  { key: 'templates', label: 'Шаблоны', min: 0 },
  { key: 'preflight', label: 'Проверка писем', min: 0 },
  { key: 'billing', label: 'Баланс', min: 0 },
  { key: 'members', label: 'Команда', min: 0 },
  { key: 'security', label: 'Безопасность', min: -1 },
]
const tabs = computed(() => ALL_TABS.filter((t) => t.min < 0 || (org.value && level.value >= t.min)))
const tab = ref(route.query.pay ? 'billing' : 'domains')
watch(tabs, (list) => { if (!list.some((t) => t.key === tab.value)) tab.value = list[0].key })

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
  <section>
    <div class="row between">
      <h1>Кабинет</h1>
      <div class="row">
        <select v-if="me && me.organizations.length > 1" v-model="orgId">
          <option v-for="o in me.organizations" :key="o.id" :value="o.id">{{ o.name }}</option>
        </select>
        <span v-if="me" class="muted">{{ me.email }}</span>
        <button class="link" @click="logout">Выйти</button>
      </div>
    </div>
    <p v-if="loading && !me" class="muted">Загрузка…</p>
    <p v-if="error" class="error">{{ error }}</p>

    <template v-if="me">
      <div v-if="!me.email_verified" class="notice">
        <p>Подтвердите почту — без этого нельзя добавлять домены, ключи и приглашать коллег.</p>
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

      <p v-if="org" class="muted">
        «{{ org.name }}» · {{ STATUS[org.status] || org.status }} · лимит {{ org.daily_limit }} писем в сутки ·
        вы {{ ROLES[org.role] || org.role }}
      </p>
      <p v-else class="muted">Вы пока не состоите ни в одной организации.</p>

      <nav class="tabs">
        <button v-for="t in tabs" :key="t.key" :class="{ active: tab === t.key }" @click="tab = t.key">{{ t.label }}</button>
      </nav>

      <div v-if="api" :key="org.id">
        <DomainsTab v-if="tab === 'domains'" :api="api" scoped :readonly="level < 1" />
        <StatsTab v-if="tab === 'stats'" :api="api" scoped />
        <MessagesTab v-if="tab === 'messages'" :api="api" scoped />
        <AccessTab v-if="tab === 'access'" :api="api" scoped />
        <WebhooksTab v-if="tab === 'webhooks'" :api="api" scoped />
        <SuppressionsTab v-if="tab === 'suppressions'" :api="api" scoped :readonly="level < 1" />
        <TemplatesTab v-if="tab === 'templates'" :key="org.id" :api="api" scoped :readonly="level < 1" />
        <PreflightTab v-if="tab === 'preflight'" :api="api" scoped :readonly="level < 1" />
        <BillingTab v-if="tab === 'billing'" :key="org.id" :api="api" :can-pay="level >= 2" />
        <MembersTab v-if="tab === 'members'" :api="api" :role="org.role" :my-id="me.id" @left="orgId = 0; run()" />
      </div>
      <SecurityTab v-if="tab === 'security'" :me="me" @changed="run" />
    </template>
  </section>
</template>
