<script setup>
import { computed, reactive, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { webApi } from '../api/web'
import { useAsync } from '../composables/useAsync'
import { setSession } from '../composables/useSession'
import Logo from '../components/ui/Logo.vue'

const route = useRoute()
const router = useRouter()
const q = (k) => (typeof route.query[k] === 'string' ? route.query[k] : '')
const invite = q('invite')
// login | register | code (второй шаг входа) | forgot | reset
const mode = ref(q('mode') === 'register' ? 'register' : 'login')
const form = reactive({ email: q('email'), password: '', org_name: '', website: '', code: '' })
const ticket = ref('')
const notice = ref('')

const TITLES = { login: 'Вход', register: 'Регистрация', code: 'Код из письма', forgot: 'Сброс пароля', reset: 'Новый пароль' }
const BUTTONS = { login: 'Войти', register: 'Создать аккаунт', code: 'Подтвердить', forgot: 'Прислать код', reset: 'Сменить пароль' }

const { loading, error, run } = useAsync(() => {
  switch (mode.value) {
    case 'login': return webApi.login({ email: form.email, password: form.password })
    case 'register': return webApi.register({ ...form, invite })
    case 'code': return webApi.login2fa(ticket.value, form.code)
    case 'forgot': return webApi.forgot(form.email)
    default: return webApi.reset({ email: form.email, code: form.code, password: form.password })
  }
})

// при регистрации по приглашению оно уже принято — сразу в кабинет
const next = computed(() => (invite && mode.value === 'register' ? '/cabinet' : q('next') || '/cabinet'))

function go(m) {
  mode.value = m
  error.value = ''
  notice.value = ''
  form.code = ''
}

async function submit() {
  const res = await run()
  if (!res) return
  if (res.token) {
    setSession(res.token)
    router.push(next.value)
  } else if (res.two_factor) {
    ticket.value = res.ticket
    go('code')
    notice.value = 'Мы отправили код на вашу почту. Можно ввести и код восстановления.'
  } else if (mode.value === 'forgot') {
    go('reset')
    form.password = ''
    notice.value = 'Если такая почта есть, на неё пришёл код. Введите его и новый пароль.'
  }
}
</script>

<template>
  <form class="card narrow" @submit.prevent="submit">
    <Logo :size="44" tile />
    <h1>{{ TITLES[mode] }}</h1>
    <p v-if="invite && mode === 'register'" class="muted">После регистрации вы сразу попадёте в организацию по приглашению.</p>
    <p v-if="notice" class="muted">{{ notice }}</p>

    <label v-if="mode !== 'code'">Почта
      <input v-model="form.email" type="email" autocomplete="email" required :readonly="mode === 'reset'" />
    </label>
    <label v-if="mode === 'code' || mode === 'reset'">Код
      <input v-model="form.code" inputmode="numeric" autocomplete="one-time-code" required minlength="4" maxlength="20" />
    </label>
    <label v-if="mode !== 'code' && mode !== 'forgot'">{{ mode === 'reset' ? 'Новый пароль' : 'Пароль' }}
      <input v-model="form.password" type="password" required
             :autocomplete="mode === 'login' ? 'current-password' : 'new-password'" />
    </label>
    <label v-if="mode === 'register' && !invite">Название компании или проекта
      <input v-model="form.org_name" required minlength="2" />
    </label>
    <input v-model="form.website" class="hp" tabindex="-1" autocomplete="off" aria-hidden="true" />
    <p v-if="error" class="error">{{ error }}</p>
    <button class="btn" :disabled="loading">{{ BUTTONS[mode] }}</button>

    <template v-if="mode === 'login'">
      <button type="button" class="link" @click="go('register')">Нет аккаунта? Регистрация</button>
      <button type="button" class="link" @click="go('forgot')">Забыли пароль?</button>
    </template>
    <button v-else type="button" class="link" @click="go('login')">Вернуться ко входу</button>
  </form>
</template>
