<script setup>
import { reactive, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { webApi } from '../api/web'
import { useAsync } from '../composables/useAsync'
import { setSession } from '../composables/useSession'

const route = useRoute()
const router = useRouter()
const mode = ref('login') // login | register
const form = reactive({ email: '', password: '', org_name: '', website: '' })

const { loading, error, run } = useAsync(() =>
  mode.value === 'login'
    ? webApi.login({ email: form.email, password: form.password })
    : webApi.register(form),
)

async function submit() {
  const res = await run()
  if (res?.token) {
    setSession(res.token)
    router.push(typeof route.query.next === 'string' ? route.query.next : '/cabinet')
  }
}
</script>

<template>
  <form class="card narrow" @submit.prevent="submit">
    <h1>{{ mode === 'login' ? 'Вход' : 'Регистрация' }}</h1>
    <label>Почта<input v-model="form.email" type="email" autocomplete="email" required /></label>
    <label>Пароль
      <input v-model="form.password" type="password" required
             :autocomplete="mode === 'login' ? 'current-password' : 'new-password'" />
    </label>
    <label v-if="mode === 'register'">Название компании или проекта
      <input v-model="form.org_name" required minlength="2" />
    </label>
    <input v-model="form.website" class="hp" tabindex="-1" autocomplete="off" aria-hidden="true" />
    <p v-if="error" class="error">{{ error }}</p>
    <button class="btn" :disabled="loading">{{ mode === 'login' ? 'Войти' : 'Создать аккаунт' }}</button>
    <button type="button" class="link" @click="mode = mode === 'login' ? 'register' : 'login'">
      {{ mode === 'login' ? 'Нет аккаунта? Регистрация' : 'Уже есть аккаунт? Войти' }}
    </button>
  </form>
</template>
