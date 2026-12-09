<script setup>
import { onMounted, reactive, ref } from 'vue'
import { adminApi } from '../../api/admin'
import { useAsync } from '../../composables/useAsync'

// Очереди KumoMTA на почтовых узлах: сколько писем ждёт, паузы, сброс.
const data = useAsync(() => adminApi.queues())
const action = useAsync((fn) => fn())
const notice = ref('')
onMounted(data.run)

const PROVIDERS = { '': 'домен вручную', google: 'Gmail', mailru: 'Mail.ru', yandex: 'Яндекс', outlook: 'Outlook' }
const ERR = { node_unreachable: 'узел не отвечает', mta_error: 'узел вернул ошибку' }
const form = reactive({ node_id: '', provider: 'google', domain: '', tenant: '', minutes: 60, reason: '' })

const payload = () => ({ ...form, node_id: form.node_id ? Number(form.node_id) : null, minutes: Number(form.minutes),
  domain: form.provider ? '' : form.domain })

async function suspend() {
  const res = await action.run(() => adminApi.suspendQueue(payload()))
  if (res) { notice.value = `Пауза поставлена (${res.suspended}).`; data.run() }
}
async function bounce() {
  const what = form.provider ? PROVIDERS[form.provider] : form.domain || 'выход ' + form.tenant
  if (!confirm(`Удалить из очереди все письма: ${what}${form.tenant ? ' через ' + form.tenant : ''}? Они получат статус «не доставлено». Отменить нельзя.`)) return
  const res = await action.run(() => adminApi.bounceQueue(payload()))
  if (res) { notice.value = 'Очередь сброшена.'; data.run() }
}
async function resume(node, s) {
  if (await action.run(() => adminApi.resumeQueue(node.id, String(s.id)))) data.run()
}
// разные версии KumoMTA называют поля по-разному — показываем что есть
const susText = (s) => [s.domain, s.tenant && `выход ${s.tenant}`, s.campaign].filter(Boolean).join(' · ') || 'всё'
const fmt = (d) => (d ? new Date(d).toLocaleString('ru-RU') : '')
</script>

<template>
  <section>
    <p v-if="notice" class="notice">{{ notice }}</p>
    <p v-if="action.error.value || data.error.value" class="error">{{ action.error.value || data.error.value }}</p>
    <div class="row between">
      <h2>Очереди на узлах</h2>
      <button class="btn ghost" :disabled="data.loading.value" @click="data.run()">Обновить</button>
    </div>

    <template v-if="data.data.value">
      <p v-if="!data.data.value.length" class="muted">Почтовых узлов нет — добавьте во вкладке «Серверы и IP».</p>
      <div v-for="n in data.data.value" :key="n.id" class="card" :class="{ off: !n.enabled }">
        <div class="row between">
          <b>{{ n.name }}</b>
          <span class="badge" :class="n.ok ? 'delivered' : 'failed'">{{ n.ok ? 'на связи' : ERR[n.error] || n.error }}</span>
        </div>
        <template v-if="n.ok">
          <p v-if="!n.queues.length" class="muted small">Очереди пусты.</p>
          <table v-else>
            <tr><th>Очередь</th><th>Ждут повтора</th><th>Готовы к отправке</th></tr>
            <tr v-for="q in n.queues" :key="q.queue">
              <td><code>{{ q.queue }}</code></td><td>{{ q.scheduled }}</td><td>{{ q.ready }}</td>
            </tr>
          </table>
          <template v-if="n.suspended.length">
            <h3>На паузе</h3>
            <table>
              <tr><th>Что</th><th>Причина</th><th>До</th><th></th></tr>
              <tr v-for="s in n.suspended" :key="s.id">
                <td>{{ susText(s) }}</td><td>{{ s.reason }}</td><td class="small">{{ fmt(s.expires) || s.duration }}</td>
                <td><button class="link" @click="resume(n, s)">Возобновить</button></td>
              </tr>
            </table>
          </template>
        </template>
      </div>
    </template>

    <h2>Пауза или сброс</h2>
    <form class="card" @submit.prevent="suspend">
      <div class="row wrap">
        <select v-model="form.node_id">
          <option value="">все узлы</option>
          <option v-for="n in data.data.value || []" :key="n.id" :value="n.id">{{ n.name }}</option>
        </select>
        <select v-model="form.provider"><option v-for="(l, k) in PROVIDERS" :key="k" :value="k">{{ l }}</option></select>
        <input v-if="!form.provider" v-model="form.domain" placeholder="example.ru" />
        <input v-model="form.tenant" placeholder="выход (необязательно): bulk, ip-1-2-3-4" />
      </div>
      <div class="row wrap">
        <label class="inline">на <input v-model="form.minutes" type="number" min="1" max="10080" class="short" /> мин</label>
        <input v-model="form.reason" placeholder="Причина" class="grow" />
        <button class="btn" :disabled="action.loading.value">Поставить на паузу</button>
        <button type="button" class="btn ghost danger" :disabled="action.loading.value" @click="bounce">Сбросить очередь</button>
      </div>
      <p class="muted small">Пауза: письма копятся и уйдут после снятия. Сброс: письма удаляются, клиент увидит «не доставлено».</p>
    </form>
  </section>
</template>
