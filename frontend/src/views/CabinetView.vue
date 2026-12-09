<script setup>
import { onMounted } from 'vue'
import { useRouter } from 'vue-router'
import { webApi } from '../api/web'
import { useAsync } from '../composables/useAsync'
import { clearSession } from '../composables/useSession'

const router = useRouter()
const { data: me, loading, error, run } = useAsync(() => webApi.me())
onMounted(run)

const STATUS = { review: 'на проверке', active: 'активна', paused: 'на паузе', blocked: 'заблокирована' }

function logout() {
  clearSession()
  router.push('/login')
}

// Разделы появятся по этапам плана (docs/plan.md)
const sections = [
  'Домены отправки', 'Ключи API и SMTP-учётки', 'Журнал писем',
  'Аналитика', 'Список подавления', 'Вебхуки',
]
</script>

<template>
  <section>
    <div class="row between">
      <h1>Кабинет</h1>
      <button class="link" @click="logout">Выйти</button>
    </div>
    <p v-if="loading" class="muted">Загрузка…</p>
    <p v-if="error" class="error">{{ error }}</p>
    <template v-if="me">
      <p class="muted">{{ me.email }}</p>
      <div v-for="org in me.organizations" :key="org.id" class="card">
        <h2>{{ org.name }}</h2>
        <p>Статус: {{ STATUS[org.status] || org.status }} · лимит {{ org.daily_limit }} писем в сутки · роль {{ org.role }}</p>
      </div>
      <div class="grid">
        <div v-for="s in sections" :key="s" class="card soon">{{ s }}<span>скоро</span></div>
      </div>
    </template>
  </section>
</template>
