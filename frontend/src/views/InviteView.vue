<script setup>
import { onMounted } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { webApi } from '../api/web'
import { useAsync } from '../composables/useAsync'
import { useSession } from '../composables/useSession'

const route = useRoute()
const router = useRouter()
const token = String(route.params.token)
const { isLoggedIn } = useSession()
const info = useAsync(() => webApi.invite(token))
const accept = useAsync(() => webApi.acceptInvite(token))
onMounted(info.run)

const ROLES = { owner: 'владелец', admin: 'администратор', developer: 'разработчик', viewer: 'наблюдатель' }

async function doAccept() {
  const res = await accept.run()
  if (res) router.push({ path: '/cabinet', query: { org: res.org_id } })
}
function toLogin(mode) {
  const next = route.fullPath
  router.push({ path: '/login', query: { mode, email: info.data.value.email, invite: token, next } })
}
</script>

<template>
  <section class="card narrow">
    <h1>Приглашение</h1>
    <p v-if="info.loading.value" class="muted">Загрузка…</p>
    <p v-if="info.error.value" class="error">{{ info.error.value }}</p>
    <template v-if="info.data.value">
      <p>Вас пригласили в «<b>{{ info.data.value.org_name }}</b>» с ролью {{ ROLES[info.data.value.role] || info.data.value.role }}.</p>
      <p class="muted">Приглашение для {{ info.data.value.email }}.</p>
      <p v-if="accept.error.value" class="error">{{ accept.error.value }}</p>
      <button v-if="isLoggedIn" class="btn" :disabled="accept.loading.value" @click="doAccept">Принять</button>
      <template v-else-if="info.data.value.has_account">
        <button class="btn" @click="toLogin('login')">Войти и принять</button>
      </template>
      <button v-else class="btn" @click="toLogin('register')">Создать аккаунт</button>
    </template>
  </section>
</template>
