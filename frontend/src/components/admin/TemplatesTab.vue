<script setup>
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { adminApi } from '../../api/admin'
import { useAsync } from '../../composables/useAsync'

// шаблоны писем: переменные {{ name }}, версии, предпросмотр (в кабинете — только своей организации)
const props = defineProps({
  api: { type: Object, default: () => adminApi },
  orgs: { type: Array, default: () => [] },
  scoped: Boolean,
  readonly: Boolean,
})

const orgFilter = ref('')
const list = useAsync(() => props.api.templates(props.scoped ? undefined : orgFilter.value || undefined))
const detail = useAsync((id, version) => props.api.template(id, version))
const action = useAsync((fn) => fn())
const preview = useAsync((payload) => props.api.previewTemplate(payload))
const hours = useAsync(() => props.api.bestHours(props.scoped ? undefined : orgFilter.value))
const notice = ref('')

const EMPTY = { org_id: '', slug: '', name: '', subject: '', html: '', text: '', sample: '{}', note: '' }
const form = reactive({ ...EMPTY })
const editing = ref(null)   // null — список; 'new' — новый; число — id шаблона
const sampleError = ref('')

const load = () => list.run()
onMounted(() => { load(); if (props.scoped) hours.run() })
watch(orgFilter, () => { load(); if (orgFilter.value) hours.run(); else hours.data.value = null })

const fmt = (d) => (d ? new Date(d).toLocaleString('ru-RU') : '—')
const localHour = (h) => {
  const d = new Date(); d.setUTCHours(h, 0, 0, 0)
  return d.toLocaleTimeString('ru-RU', { hour: '2-digit', minute: '2-digit' })
}
const topHours = computed(() => [...(hours.data.value || [])].sort((a, b) => b.n - a.n).slice(0, 3))

function parseSample() {
  try {
    const v = JSON.parse(form.sample || '{}')
    if (typeof v !== 'object' || Array.isArray(v) || v === null) throw new Error()
    sampleError.value = ''
    return v
  } catch {
    sampleError.value = 'Пример переменных — JSON-объект, например {"name": "Анна"}'
    return null
  }
}

function startNew() {
  Object.assign(form, EMPTY, { org_id: orgFilter.value || '' })
  editing.value = 'new'
  preview.data.value = null
  notice.value = ''
}

async function open(id, version) {
  const t = await detail.run(id, version)
  if (!t) return
  Object.assign(form, {
    org_id: t.org_id, slug: t.slug, name: t.name, subject: t.content.subject, html: t.content.html,
    text: t.content.text, sample: JSON.stringify(t.content.sample || {}, null, 2), note: '',
  })
  editing.value = id
  notice.value = ''
  runPreview()
}

function runPreview() {
  const variables = parseSample()
  if (variables) preview.run({ subject: form.subject, html: form.html, text: form.text, variables })
}

async function save() {
  const sample = parseSample()
  if (!sample) return
  const payload = { ...form, sample, org_id: form.org_id ? Number(form.org_id) : undefined }
  const res = await action.run(() => (editing.value === 'new'
    ? props.api.createTemplate(payload) : props.api.saveTemplate(editing.value, payload)))
  if (!res) return
  notice.value = `Сохранено, текущая версия — ${res.version}.`
  await Promise.all([load(), open(res.id)])
}

async function makeCurrent(version) {
  if (await action.run(() => props.api.setTemplateVersion(editing.value, version))) {
    notice.value = `Текущая версия — ${version}. Письма по этому шаблону пойдут с ней.`
    await Promise.all([load(), open(editing.value)])
  }
}

async function remove() {
  if (!confirm(`Удалить шаблон «${form.name}» со всеми версиями?`)) return
  if (await action.run(() => props.api.deleteTemplate(editing.value))) {
    editing.value = null
    load()
  }
}

const previewDoc = computed(() => {
  const p = preview.data.value
  if (!p) return ''
  return p.html || `<pre style="white-space:pre-wrap;font:14px sans-serif">${(p.text || '').replace(/[<&]/g, (c) => (c === '<' ? '&lt;' : '&amp;'))}</pre>`
})
</script>

<template>
  <div>
    <p class="muted small">
      Шаблон хранит тему и текст письма с переменными: <code v-pre>{{ name }}</code>,
      <code v-pre>{{ name | друг }}</code> (значение по умолчанию), <code v-pre>{{ user.city }}</code>.
      Отправка: <code>"template": "имя"</code> и <code>"variables": {…}</code>, у получателя — свои
      <code>"variables"</code>. Каждое сохранение — новая версия; откатиться можно на любую.
    </p>

    <template v-if="editing === null">
      <div class="row">
        <select v-if="!scoped" v-model="orgFilter">
          <option value="">Все клиенты</option>
          <option v-for="o in orgs" :key="o.id" :value="o.id">{{ o.name }}</option>
        </select>
        <button v-if="!readonly" class="btn" @click="startNew">Новый шаблон</button>
      </div>
      <p v-if="topHours.length" class="muted small">
        Чаще всего открывают письма в {{ topHours.map((h) => localHour(h.hour)).join(', ') }} (ваше время, за 30 дней).
        <code>"send_at": "optimal"</code> отправит каждому в его привычный час.
      </p>
      <p v-if="list.error.value" class="error">{{ list.error.value }}</p>
      <p v-if="list.data.value && !list.data.value.length" class="muted">Шаблонов пока нет.</p>
      <table v-else-if="list.data.value">
        <tr><th>Имя для API</th><th>Название</th><th v-if="!scoped">Клиент</th><th>Тема</th><th>Версия</th><th>Писем за 30 дн.</th><th>Изменён</th></tr>
        <tr v-for="t in list.data.value" :key="t.id" class="clickable" @click="open(t.id)">
          <td><code>{{ t.slug }}</code></td><td>{{ t.name }}</td><td v-if="!scoped">{{ t.org_name }}</td>
          <td>{{ t.subject }}</td><td>{{ t.version }} из {{ t.versions }}</td><td>{{ t.sent_30d }}</td>
          <td>{{ fmt(t.updated_at) }}</td>
        </tr>
      </table>
    </template>

    <template v-else>
      <div class="row between">
        <h2>{{ editing === 'new' ? 'Новый шаблон' : form.name }}</h2>
        <button class="link" @click="editing = null">← К списку</button>
      </div>
      <p v-if="action.error.value" class="error">{{ action.error.value }}</p>
      <p v-if="notice" class="muted">{{ notice }}</p>

      <div class="split">
        <form class="card" @submit.prevent="save">
          <label v-if="!scoped && editing === 'new'">Клиент
            <select v-model="form.org_id" required>
              <option v-for="o in orgs" :key="o.id" :value="o.id">{{ o.name }}</option>
            </select>
          </label>
          <label>Имя для API<input v-model="form.slug" required maxlength="64" placeholder="welcome" :disabled="readonly" /></label>
          <label>Название<input v-model="form.name" required maxlength="120" :disabled="readonly" /></label>
          <label>Тема<input v-model="form.subject" required maxlength="998" :disabled="readonly" /></label>
          <label>HTML<textarea v-model="form.html" rows="12" :disabled="readonly" /></label>
          <label>Текст (необязательно)<textarea v-model="form.text" rows="4" :disabled="readonly" /></label>
          <label>Пример переменных для предпросмотра (JSON)<textarea v-model="form.sample" rows="4" :disabled="readonly" /></label>
          <p v-if="sampleError" class="error">{{ sampleError }}</p>
          <label v-if="!readonly">Что изменилось (необязательно)<input v-model="form.note" maxlength="300" /></label>
          <div class="row">
            <button v-if="!readonly" class="btn" :disabled="action.loading.value">Сохранить</button>
            <button type="button" class="btn ghost" @click="runPreview">Предпросмотр</button>
            <button v-if="!readonly && editing !== 'new'" type="button" class="btn ghost danger" @click="remove">Удалить</button>
          </div>
        </form>

        <div>
          <div class="card">
            <h3>Предпросмотр</h3>
            <p v-if="preview.error.value" class="error">{{ preview.error.value }}</p>
            <template v-if="preview.data.value">
              <p><b>Тема:</b> {{ preview.data.value.subject }}</p>
              <p v-if="preview.data.value.missing.length" class="danger small">
                Нет значений для: {{ preview.data.value.missing.join(', ') }} — подставится пусто.
              </p>
              <p v-if="preview.data.value.variables.length" class="muted small">
                Переменные: {{ preview.data.value.variables.join(', ') }}
              </p>
              <iframe class="preview" sandbox="" :srcdoc="previewDoc" title="Предпросмотр письма"></iframe>
            </template>
            <p v-else class="muted small">Нажмите «Предпросмотр».</p>
          </div>

          <div v-if="detail.data.value && editing !== 'new'" class="card">
            <h3>Версии</h3>
            <table>
              <tr v-for="v in detail.data.value.versions" :key="v.version">
                <td>{{ v.version }}<span v-if="v.version === detail.data.value.version" class="badge delivered">текущая</span></td>
                <td class="small">{{ fmt(v.created_at) }}</td>
                <td class="small">{{ v.note || v.subject }}</td>
                <td>
                  <button class="link" @click="open(editing, v.version)">открыть</button>
                  <button v-if="!readonly && v.version !== detail.data.value.version" class="link" @click="makeCurrent(v.version)">сделать текущей</button>
                </td>
              </tr>
            </table>
            <p class="muted small">Открытая старая версия при сохранении станет новой текущей.</p>
          </div>
        </div>
      </div>
    </template>
  </div>
</template>

<style scoped>
.split { display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 1fr); gap: 16px; align-items: start; }
@media (max-width: 900px) { .split { grid-template-columns: 1fr; } }
.preview { width: 100%; height: 420px; border: 1px solid var(--line, #ddd); border-radius: 8px; background: #fff; }
.clickable { cursor: pointer; }
</style>
