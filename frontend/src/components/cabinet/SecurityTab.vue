<script setup>
import { reactive, ref } from 'vue'
import { webApi } from '../../api/web'
import { useAsync } from '../../composables/useAsync'
import { setSession } from '../../composables/useSession'

// Пароль и вход по коду с почты. me — профиль из /web/me.
const props = defineProps({ me: { type: Object, required: true } })
const emit = defineEmits(['changed'])

const action = useAsync((fn) => fn())
const notice = ref('')

const pw = reactive({ old: '', new: '' })
async function changePassword() {
  const res = await action.run(() => webApi.changePassword(pw.old, pw.new))
  if (!res) return
  setSession(res.token)   // старые сессии на других устройствах больше не работают
  Object.assign(pw, { old: '', new: '' })
  notice.value = 'Пароль изменён. На других устройствах нужно войти заново.'
}

const codeSent = ref(false)
const code = ref('')
const recovery = ref([])
async function send2fa() {
  if (await action.run(() => webApi.send2fa())) {
    codeSent.value = true
    notice.value = 'Код отправлен на почту.'
  }
}
async function enable2fa() {
  const res = await action.run(() => webApi.enable2fa(code.value))
  if (!res) return
  recovery.value = res.recovery_codes
  codeSent.value = false
  code.value = ''
  notice.value = ''
  emit('changed')
}
const disablePw = ref('')
async function disable2fa() {
  if (await action.run(() => webApi.disable2fa(disablePw.value))) {
    disablePw.value = ''
    notice.value = 'Вход по коду выключен.'
    emit('changed')
  }
}
</script>

<template>
  <section>
    <p v-if="notice" class="notice">{{ notice }}</p>
    <p v-if="action.error.value" class="error">{{ action.error.value }}</p>

    <form class="card" @submit.prevent="changePassword">
      <h2>Пароль</h2>
      <label>Текущий пароль<input v-model="pw.old" type="password" autocomplete="current-password" required /></label>
      <label>Новый пароль (от 10 символов)<input v-model="pw.new" type="password" autocomplete="new-password" required minlength="10" /></label>
      <button class="btn" :disabled="action.loading.value">Сменить пароль</button>
    </form>

    <div class="card">
      <h2>Вход по коду с почты</h2>
      <div v-if="recovery.length" class="notice">
        <p><b>Коды восстановления</b> — сохраните их сейчас, больше они не покажутся. Каждый работает один раз,
          если письмо с кодом не приходит.</p>
        <p><code v-for="c in recovery" :key="c" class="recovery">{{ c }}</code></p>
      </div>
      <template v-if="props.me.two_factor">
        <p>Включён. При входе после пароля мы присылаем код на почту. Осталось кодов восстановления: {{ props.me.recovery_left }}.</p>
        <form class="row wrap" @submit.prevent="disable2fa">
          <input v-model="disablePw" type="password" placeholder="Пароль для выключения" autocomplete="current-password" required />
          <button class="btn ghost" :disabled="action.loading.value">Выключить</button>
        </form>
      </template>
      <template v-else>
        <p class="muted">Защищает аккаунт, даже если пароль утёк: без кода с почты войти нельзя.</p>
        <p v-if="!props.me.email_verified" class="muted">Сначала подтвердите почту.</p>
        <button v-else-if="!codeSent" class="btn" :disabled="action.loading.value" @click="send2fa">Включить</button>
        <form v-else class="row wrap" @submit.prevent="enable2fa">
          <input v-model="code" inputmode="numeric" placeholder="Код из письма" required minlength="4" maxlength="20" />
          <button class="btn" :disabled="action.loading.value">Подтвердить</button>
          <button type="button" class="link" @click="send2fa">Прислать ещё раз</button>
        </form>
      </template>
    </div>
  </section>
</template>
