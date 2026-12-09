<script setup>
import { onMounted, reactive, ref } from 'vue'
import { adminApi } from '../../api/admin'
import { useAsync } from '../../composables/useAsync'

const list = useAsync(() => adminApi.tariffs())
const action = useAsync((fn) => fn())
onMounted(() => list.run())

const EMPTY = { name: '', price_per_1000: 0, daily_limit: 0, description: '', active: true }
const form = reactive({ ...EMPTY })
const editing = ref(null)
function edit(t) {
  editing.value = t.id
  Object.assign(form, { name: t.name, price_per_1000: Number(t.price_per_1000), daily_limit: t.daily_limit,
    description: t.description, active: t.active })
}
function reset() {
  editing.value = null
  Object.assign(form, EMPTY)
}
async function save() {
  const payload = { ...form }
  const ok = await action.run(() => (editing.value ? adminApi.updateTariff(editing.value, payload) : adminApi.createTariff(payload)))
  if (ok) { reset(); list.run() }
}
async function remove(t) {
  if (confirm(`Удалить тариф «${t.name}»?`) && await action.run(() => adminApi.deleteTariff(t.id))) list.run()
}
const rub = (v) => `${Number(v || 0).toLocaleString('ru-RU', { maximumFractionDigits: 2 })} ₽`
</script>

<template>
  <div>
    <p class="muted small">
      Цена списывается с баланса клиента за каждое принятое письмо (рассылки и транзакционные; тестовые бесплатно).
      Без тарифа или с ценой 0 — бесплатно. Лимит тарифа ставится клиенту при выборе тарифа. Тариф по умолчанию и ЮKassa — во вкладке «Настройки».
    </p>
    <form class="card" @submit.prevent="save">
      <div class="row wrap">
        <label class="grow">Название<input v-model="form.name" required /></label>
        <label>Цена за 1000 писем, ₽<input v-model.number="form.price_per_1000" type="number" min="0" step="0.01" /></label>
        <label>Лимит в сутки (0 — не менять)<input v-model.number="form.daily_limit" type="number" min="0" /></label>
        <label class="row small"><input v-model="form.active" type="checkbox" /> доступен</label>
      </div>
      <label>Описание<input v-model="form.description" maxlength="500" /></label>
      <div class="row">
        <button class="btn" :disabled="action.loading.value">{{ editing ? 'Сохранить' : 'Добавить тариф' }}</button>
        <button v-if="editing" type="button" class="link" @click="reset">Отмена</button>
      </div>
    </form>
    <p v-if="action.error.value" class="error">{{ action.error.value }}</p>
    <table v-if="list.data.value?.length">
      <tr><th>#</th><th>Название</th><th>За 1000</th><th>Лимит</th><th>Клиентов</th><th></th></tr>
      <tr v-for="t in list.data.value" :key="t.id" :class="{ muted: !t.active }">
        <td>{{ t.id }}</td><td>{{ t.name }}<div class="small muted">{{ t.description }}</div></td>
        <td>{{ rub(t.price_per_1000) }}</td><td>{{ t.daily_limit || '—' }}</td><td>{{ t.clients }}</td>
        <td><button class="link" @click="edit(t)">Изменить</button> <button class="link danger" @click="remove(t)">Удалить</button></td>
      </tr>
    </table>
    <p v-else-if="list.data.value" class="muted">Тарифов нет — все клиенты отправляют бесплатно.</p>
  </div>
</template>
