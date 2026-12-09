<script setup>
import { onMounted, reactive } from 'vue'
import { adminApi } from '../../api/admin'
import { useAsync } from '../../composables/useAsync'

// проверка рассылки перед отправкой: тест письма + последние проверки (в кабинете — только своей организации)
const props = defineProps({
  api: { type: Object, default: () => adminApi },
  scoped: Boolean,
  readonly: Boolean,
})

const list = useAsync(() => props.api.preflightChecks())
const test = useAsync((payload) => props.api.preflightTest(payload))
onMounted(() => list.run())
const form = reactive({ subject: '', html: '' })
const fmt = (d) => (d ? new Date(d).toLocaleString('ru-RU') : '—')
</script>

<template>
  <div>
    <p class="muted small">
      Каждая массовая рассылка проверяется перед отправкой: ссылка отписки, битые ссылки, домены из чёрных списков,
      вес письма, доля картинок, спам-фильтр. Не прошла — письма не уходят. Вставьте <code v-pre>{{unsubscribe_url}}</code>
      в письмо — подставим ссылку отписки для каждого получателя.
    </p>
    <form v-if="!readonly" class="card" @submit.prevent="test.run({ ...form })">
      <label>Тема<input v-model="form.subject" maxlength="998" /></label>
      <label>HTML письма<textarea v-model="form.html" rows="8" required /></label>
      <button class="btn" :disabled="test.loading.value">{{ test.loading.value ? 'Проверяем…' : 'Проверить письмо' }}</button>
    </form>
    <p v-if="test.error.value" class="error">{{ test.error.value }}</p>
    <div v-if="test.data.value" class="card">
      <h3 :class="test.data.value.ok ? '' : 'danger'">
        {{ test.data.value.ok ? 'Можно отправлять' : 'Не пройдёт проверку' }} — оценка {{ test.data.value.score }}/100
      </h3>
      <p v-if="!test.data.value.problems.length" class="muted">Проблем не нашли.</p>
      <ul>
        <li v-for="(p, i) in test.data.value.problems" :key="i" :class="{ danger: p.fatal }">
          {{ p.text }} <span v-if="p.penalty" class="muted small">−{{ p.penalty }}</span>
        </li>
      </ul>
    </div>

    <h2>Последние проверки</h2>
    <p v-if="list.data.value && !list.data.value.length" class="muted">Проверок ещё не было.</p>
    <table v-else-if="list.data.value">
      <tr><th>Когда</th><th v-if="!scoped">Клиент</th><th>Тема</th><th>Итог</th><th>Проблемы</th></tr>
      <tr v-for="r in list.data.value" :key="r.hash">
        <td>{{ fmt(r.created_at) }}</td><td v-if="!scoped">{{ r.org_name }}</td><td>{{ r.subject }}</td>
        <td><span class="badge" :class="r.ok ? 'delivered' : 'failed'">{{ r.ok ? 'прошла' : 'блок' }}</span> {{ r.score }}</td>
        <td class="small">{{ r.problems.map((p) => p.text).join(' · ') }}</td>
      </tr>
    </table>
  </div>
</template>
