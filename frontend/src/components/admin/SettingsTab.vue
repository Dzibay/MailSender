<script setup>
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { adminApi } from '../../api/admin'
import { useAsync } from '../../composables/useAsync'
import Icon from '../ui/Icon.vue'

const props = defineProps({ orgs: { type: Array, default: () => [] } })
const emit = defineEmits(['go'])

const settings = useAsync(() => adminApi.settings())
const tariffs = useAsync(() => adminApi.tariffs())
const flow = useAsync(() => adminApi.flow())
const action = useAsync((fn) => fn())
const notice = ref('')
onMounted(() => { settings.run(); tariffs.run(); flow.run() })

const MASK = '••••••'
const form = reactive({})      // что сейчас в полях
const saved = reactive({})     // что лежит в базе
watch(() => settings.data.value, (d) => {
  if (!d) return
  for (const g of d.groups) for (const f of g.fields) { form[f.key] = f.value; saved[f.key] = f.value }
})

const groups = computed(() => settings.data.value?.groups || [])
const current = ref('access')
const search = ref('')
const shown = computed(() => {
  const q = search.value.trim().toLowerCase()
  if (!q) return groups.value.filter((g) => g.key === current.value)
  return groups.value
    .map((g) => ({ ...g, fields: g.fields.filter((f) => `${f.label} ${f.hint || ''} ${g.title}`.toLowerCase().includes(q)) }))
    .filter((g) => g.fields.length)
})

const dirtyKeys = (g) => g.fields.filter((f) => (form[f.key] ?? '') !== (saved[f.key] ?? '')).map((f) => f.key)
const dirtyCount = (g) => dirtyKeys(g).length
const isOn = (key) => (form[key] || FIELD.value[key]?.default) === '1'
const FIELD = computed(() => Object.fromEntries(groups.value.flatMap((g) => g.fields).map((f) => [f.key, f])))
const off = (f) => f.depends && !isOn(f.depends)

// подпись значения по умолчанию — для пустого поля
function defaultText(f) {
  if (f.default === '' || f.default == null) return ''
  if (f.type === 'bool') return f.default === '1' ? 'включено' : 'выключено'
  if (f.type === 'select') return f.options.find((o) => o[0] === f.default)?.[1] || f.default
  if (f.type === 'exit') return exitTitle(f.default)
  return `${f.default}${f.unit ? ' ' + f.unit : ''}`
}
const exits = computed(() => (flow.data.value?.exits || []).filter((e) => e.kind !== 'own'))
const exitTitle = (name) => exits.value.find((e) => e.exit === name)?.title || name

// проверка на месте — подсветка поля, а не ошибка после сохранения
function problem(f) {
  const v = (form[f.key] ?? '').toString().trim()
  if (!v || f.type === 'secret') return ''
  if (['int', 'num'].includes(f.type)) {
    const n = Number(v.replace(',', '.'))
    if (!Number.isFinite(n) || n < 0) return 'нужно число не меньше 0'
    if (f.type === 'int' && !Number.isInteger(n)) return 'нужно целое число'
    if (f.unit === 'из 100' && n > 100) return 'от 0 до 100'
  }
  if (f.type === 'email' && !/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(v)) return 'это не похоже на почту'
  if (f.type === 'url' && !/^https?:\/\//.test(v)) return 'адрес начинается с http:// или https://'
  return ''
}
const hasProblems = (g) => g.fields.some((f) => problem(f))

async function save(g) {
  const keys = dirtyKeys(g)
  if (!keys.length || hasProblems(g)) return
  const values = Object.fromEntries(keys.map((k) => [k, (form[k] ?? '').toString()]))
  if (await action.run(() => adminApi.saveSettings(values))) {
    notice.value = `«${g.title}»: сохранено.`
    settings.run()
    if (keys.some((k) => FIELD.value[k].type === 'exit')) flow.run()
  }
}
function reset(g) {
  for (const k of dirtyKeys(g)) form[k] = saved[k]
}
function pick(key) {
  current.value = key
  search.value = ''
  notice.value = ''
  action.error.value = ''
}

const testTo = ref('')
async function testMail() {
  const res = await action.run(() => adminApi.settingsTestMail(testTo.value))
  if (res) notice.value = res.ok ? 'Проверочное письмо отправлено.' : 'Не ушло: проверьте, от чьего имени и с какого адреса, и почтовый узел.'
}
</script>

<template>
  <div v-if="settings.data.value" class="settings-page">
    <nav class="menu card">
      <input v-model="search" type="search" placeholder="Поиск настройки" class="find" />
      <button v-for="g in groups" :key="g.key" class="item" :class="{ active: !search && current === g.key }"
              @click="pick(g.key)">
        <Icon :name="g.icon" :size="16" /> <span class="grow">{{ g.title }}</span>
        <span v-if="dirtyCount(g)" class="dot-dirty" title="Есть несохранённые изменения"></span>
      </button>
    </nav>

    <div class="panel">
      <p v-if="action.error.value" class="error">{{ action.error.value }}</p>
      <p v-if="notice" class="notice small">{{ notice }}</p>
      <p v-if="search && !shown.length" class="muted">Ничего не нашлось.</p>

      <section v-for="g in shown" :key="g.key" class="card group">
        <header>
          <h3><Icon :name="g.icon" :size="18" /> {{ g.title }}</h3>
          <p class="muted small">{{ g.about }}</p>
        </header>

        <!-- служебная почта: состояние и проверка -->
        <p v-if="g.key === 'system_mail'" :class="settings.data.value.mail_ready ? 'notice small' : 'notice warn small'">
          {{ settings.data.value.mail_ready ? 'Служебная почта настроена.' : 'Служебная почта не настроена: выберите организацию и адрес — домен должен быть подтверждён.' }}
        </p>

        <div class="fields">
          <div v-for="f in g.fields" :key="f.key" class="field" :class="{ off: off(f), sub: f.depends, bool: f.type === 'bool' }">
            <template v-if="f.type === 'bool'">
              <label class="switch">
                <input type="checkbox" :checked="isOn(f.key)" @change="form[f.key] = $event.target.checked ? '1' : '0'" />
                <span class="track"></span>
                <span><b>{{ f.label }}</b><span v-if="f.hint" class="hint">{{ f.hint }}</span></span>
              </label>
            </template>
            <template v-else>
              <label :for="'s-' + f.key"><b>{{ f.label }}</b></label>
              <div class="control">
                <select v-if="f.type === 'select'" :id="'s-' + f.key" v-model="form[f.key]" :disabled="off(f)">
                  <option v-if="!form[f.key]" value="">по умолчанию ({{ defaultText(f) }})</option>
                  <option v-for="o in f.options" :key="o[0]" :value="o[0]">{{ o[1] }}</option>
                  <option v-if="form[f.key] && !f.options.some((o) => o[0] === form[f.key])" :value="form[f.key]">код {{ form[f.key] }}</option>
                </select>
                <select v-else-if="f.type === 'org'" :id="'s-' + f.key" v-model="form[f.key]">
                  <option value="">не выбрана</option>
                  <option v-for="o in props.orgs" :key="o.id" :value="String(o.id)">{{ o.name }}</option>
                </select>
                <select v-else-if="f.type === 'tariff'" :id="'s-' + f.key" v-model="form[f.key]">
                  <option value="">без тарифа</option>
                  <option v-for="t in tariffs.data.value || []" :key="t.id" :value="String(t.id)">{{ t.name }}</option>
                </select>
                <select v-else-if="f.type === 'exit'" :id="'s-' + f.key" v-model="form[f.key]">
                  <option value="">нет запасного</option>
                  <option v-for="e in exits" :key="e.exit" :value="e.exit">{{ e.title }}</option>
                  <option v-if="form[f.key] && !exits.some((e) => e.exit === form[f.key])" :value="form[f.key]">{{ form[f.key] }}</option>
                </select>
                <input v-else :id="'s-' + f.key" v-model="form[f.key]" :disabled="off(f)"
                       :type="f.type === 'secret' ? 'password' : f.type === 'email' ? 'email' : 'text'"
                       :inputmode="['int', 'num'].includes(f.type) ? 'decimal' : null"
                       :autocomplete="f.type === 'secret' ? 'new-password' : 'off'"
                       :placeholder="f.type === 'secret' ? (saved[f.key] === MASK ? 'сохранён — введите новый, чтобы заменить' : 'не задан') : (defaultText(f) ? 'по умолчанию ' + defaultText(f) : '')"
                       :class="{ num: ['int', 'num'].includes(f.type), bad: problem(f) }"
                       @focus="f.type === 'secret' && form[f.key] === MASK && (form[f.key] = '')"
                       @blur="f.type === 'secret' && !form[f.key] && saved[f.key] === MASK && (form[f.key] = MASK)" />
                <span v-if="f.unit" class="unit">{{ f.unit }}</span>
              </div>
              <span v-if="problem(f)" class="hint danger">{{ problem(f) }}</span>
              <span v-else-if="f.hint" class="hint">{{ f.hint }}</span>
            </template>
          </div>
        </div>

        <footer class="row wrap">
          <button class="btn" :disabled="action.loading.value || !dirtyCount(g) || hasProblems(g)" @click="save(g)">
            Сохранить{{ dirtyCount(g) ? ` (${dirtyCount(g)})` : '' }}
          </button>
          <button v-if="dirtyCount(g)" class="btn ghost" @click="reset(g)">Отменить</button>
          <span class="grow"></span>
          <button v-if="g.key === 'trust'" class="link small" @click="emit('go', 'clients')">Перетащить клиентов →</button>
          <button v-if="g.key === 'delivery'" class="link small" @click="emit('go', 'flow')">Схема потоков →</button>
          <button v-if="g.key === 'preflight'" class="link small" @click="emit('go', 'preflight')">Проверки рассылок →</button>
          <button v-if="g.key === 'monitoring'" class="link small" @click="emit('go', 'reputation')">Репутация →</button>
          <button v-if="g.key === 'access'" class="link small" @click="emit('go', 'tariffs')">Тарифы →</button>
        </footer>

        <form v-if="g.key === 'system_mail'" class="row wrap test" @submit.prevent="testMail">
          <input v-model="testTo" type="email" placeholder="Куда прислать проверочное письмо" required class="grow" />
          <button class="btn ghost" :disabled="action.loading.value || dirtyCount(g) > 0"
                  :title="dirtyCount(g) ? 'Сначала сохраните изменения' : ''">Проверить</button>
        </form>
      </section>
    </div>
  </div>
  <p v-else-if="settings.error.value" class="error">{{ settings.error.value }}</p>
</template>

<style scoped>
.settings-page { display: grid; grid-template-columns: 250px minmax(0, 1fr); gap: 16px; align-items: start; }
.menu { position: sticky; top: 16px; padding: 8px; display: flex; flex-direction: column; gap: 2px; }
.menu .find { margin-bottom: 6px; }
.item { display: flex; align-items: center; gap: 8px; text-align: left; border: 0; background: none; padding: 8px 10px;
  border-radius: var(--radius-sm); color: var(--muted); font: inherit; font-size: 14px; cursor: pointer; }
.item:hover { background: var(--surface-2); color: var(--text); }
.item.active { background: var(--accent-soft); color: var(--accent-dark, var(--accent)); font-weight: 600; }
.item .grow { flex: 1; }
.dot-dirty { width: 8px; height: 8px; border-radius: 50%; background: var(--warn); }
.panel { display: flex; flex-direction: column; gap: 16px; min-width: 0; }
.group header h3 { display: flex; align-items: center; gap: 8px; margin: 0 0 4px; font-size: 18px; }
.group header p { margin: 0 0 14px; max-width: 70ch; }
.fields { display: flex; flex-direction: column; }
.field { display: flex; flex-direction: column; gap: 6px; padding: 12px 0; border-top: 1px solid var(--border); }
.field:first-child { border-top: 0; padding-top: 4px; }
.field > label { margin: 0; font-size: 14px; }
.field b { font-weight: 600; }
.field.sub { padding-left: 22px; border-left: 2px solid var(--border); margin-left: 8px; border-top: 0; padding-top: 6px; padding-bottom: 6px; }
.field.off { opacity: .45; }
.control { display: flex; align-items: center; gap: 8px; }
.control input, .control select { max-width: 420px; width: 100%; margin: 0; }
.control input.num { max-width: 160px; }
.control input.bad { border-color: var(--danger); }
.unit { color: var(--muted); font-size: 13px; white-space: nowrap; }
.hint { display: block; color: var(--muted); font-size: 13px; font-weight: 400; }
.hint.danger { color: var(--danger); }
.switch { display: flex; flex-direction: row; align-items: flex-start; gap: 12px; cursor: pointer; margin: 0; font-size: 14px; }
.switch input { position: absolute; opacity: 0; width: 1px; height: 1px; }
.track { flex: 0 0 38px; height: 22px; border-radius: 99px; background: #c9d2e3; position: relative; transition: background .15s; margin-top: 1px; }
.track::after { content: ''; position: absolute; top: 3px; left: 3px; width: 16px; height: 16px; border-radius: 50%; background: #fff;
  box-shadow: 0 1px 2px rgba(0, 0, 0, .2); transition: transform .15s; }
.switch input:checked + .track { background: var(--accent); }
.switch input:checked + .track::after { transform: translateX(16px); }
.switch input:focus-visible + .track { outline: 2px solid var(--accent); outline-offset: 2px; }
footer { margin-top: 14px; padding-top: 14px; border-top: 1px solid var(--border); gap: 10px; align-items: center; }
footer .grow { flex: 1; }
.test { margin-top: 12px; gap: 10px; }
.test .grow { flex: 1; min-width: 220px; }
@media (max-width: 860px) {
  .settings-page { grid-template-columns: 1fr; }
  .menu { position: static; flex-direction: row; flex-wrap: wrap; }
  .menu .find { width: 100%; }
}
</style>
