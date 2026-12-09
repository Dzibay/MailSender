<script setup>
import { onMounted, ref } from 'vue'
import { useRoute } from 'vue-router'
import { post, request } from '../api/http'
import { useAsync } from '../composables/useAsync'

const token = useRoute().params.token
const info = useAsync(() => request(`/api/u/${encodeURIComponent(token)}/info`))
const send = useAsync(() => post(`/api/u/${encodeURIComponent(token)}`))
const done = ref(false)

onMounted(async () => {
  const res = await info.run()
  if (res?.unsubscribed) done.value = true
})
async function unsubscribe() {
  if (await send.run()) done.value = true
}
</script>

<template>
  <div class="card narrow">
    <h1>Отписка от рассылки</h1>
    <p v-if="info.loading.value" class="muted">Загружаем…</p>
    <p v-else-if="info.error.value" class="error">Ссылка недействительна или устарела.</p>
    <template v-else-if="info.data.value">
      <template v-if="done">
        <p>Готово. Адрес <b>{{ info.data.value.email }}</b> больше не будет получать рассылки от
          <b>{{ info.data.value.brand }}</b>.</p>
        <p class="muted small">Служебные письма (подтверждения, чеки, восстановление пароля) продолжат приходить.</p>
      </template>
      <template v-else>
        <p>Отписать <b>{{ info.data.value.email }}</b> от рассылок <b>{{ info.data.value.brand }}</b>?</p>
        <p v-if="send.error.value" class="error">{{ send.error.value }}</p>
        <button class="btn" :disabled="send.loading.value" @click="unsubscribe">Отписаться</button>
      </template>
    </template>
  </div>
</template>
