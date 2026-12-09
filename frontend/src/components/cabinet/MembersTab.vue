<script setup>
import { onMounted, reactive, ref } from 'vue'
import { useAsync } from '../../composables/useAsync'

// Участники организации. role — роль текущего пользователя, myId — его id.
const props = defineProps({ api: { type: Object, required: true }, role: String, myId: Number })
const emit = defineEmits(['left'])

const ROLES = { owner: 'Владелец', admin: 'Администратор', developer: 'Разработчик', viewer: 'Наблюдатель' }
const HINTS = {
  owner: 'всё, включая владельцев',
  admin: 'всё, кроме владельцев',
  developer: 'домены, ключи, вебхуки, подавления',
  viewer: 'только смотрит, ключи и вебхуки не видит',
}
const LEVEL = { viewer: 0, developer: 1, admin: 2, owner: 3 }
const canManage = () => LEVEL[props.role] >= LEVEL.admin
const canEdit = (m) => canManage() && m.user_id !== props.myId && (m.role !== 'owner' || props.role === 'owner')
const roleOptions = () => Object.keys(ROLES).filter((r) => r !== 'owner' || props.role === 'owner')

const list = useAsync(() => props.api.members())
const action = useAsync((fn) => fn())
onMounted(list.run)

const form = reactive({ email: '', role: 'developer' })
const link = ref('')
async function invite() {
  link.value = ''
  const res = await action.run(() => props.api.invite(form.email, form.role))
  if (!res) return
  if (!res.sent) link.value = res.link
  form.email = ''
  list.run()
}
async function setRole(m, role) {
  await action.run(() => props.api.setRole(m.user_id, role))
  list.run()   // и при отказе: вернуть в списке прежнюю роль
}
async function remove(m) {
  const self = m.user_id === props.myId
  if (!confirm(self ? 'Выйти из организации?' : `Убрать ${m.email} из организации?`)) return
  if (await action.run(() => props.api.removeMember(m.user_id))) (self ? emit('left') : list.run())
}
async function revoke(inv) {
  if (await action.run(() => props.api.revokeInvite(inv.id))) list.run()
}
const fmt = (d) => (d ? new Date(d).toLocaleDateString('ru-RU') : '—')
</script>

<template>
  <section>
    <form v-if="canManage()" class="card row wrap" @submit.prevent="invite">
      <input v-model="form.email" type="email" placeholder="Почта сотрудника" required />
      <select v-model="form.role">
        <option v-for="r in roleOptions()" :key="r" :value="r">{{ ROLES[r] }} — {{ HINTS[r] }}</option>
      </select>
      <button class="btn" :disabled="action.loading.value">Пригласить</button>
    </form>
    <p v-if="link" class="notice">Письмо не ушло (почта платформы ещё не настроена). Передайте ссылку сами: <code>{{ link }}</code></p>
    <p v-if="action.error.value" class="error">{{ action.error.value }}</p>
    <p v-if="list.error.value" class="error">{{ list.error.value }}</p>

    <table v-if="list.data.value">
      <tr><th>Почта</th><th>Роль</th><th>Вход по коду</th><th>С нами с</th><th></th></tr>
      <tr v-for="m in list.data.value.members" :key="m.user_id">
        <td>{{ m.email }}<span v-if="m.user_id === myId" class="muted"> (вы)</span></td>
        <td>
          <select v-if="canEdit(m)" :value="m.role" @change="setRole(m, $event.target.value)">
            <option v-for="r in roleOptions()" :key="r" :value="r">{{ ROLES[r] }}</option>
          </select>
          <template v-else>{{ ROLES[m.role] || m.role }}</template>
        </td>
        <td>{{ m.two_factor ? 'да' : 'нет' }}</td>
        <td>{{ fmt(m.created_at) }}</td>
        <td>
          <button v-if="canEdit(m) || m.user_id === myId" class="link" @click="remove(m)">
            {{ m.user_id === myId ? 'Выйти' : 'Убрать' }}
          </button>
        </td>
      </tr>
    </table>

    <template v-if="list.data.value?.invites.length">
      <h2>Ждут ответа</h2>
      <table>
        <tr v-for="inv in list.data.value.invites" :key="inv.id">
          <td>{{ inv.email }}</td><td>{{ ROLES[inv.role] }}</td><td>до {{ fmt(inv.expires_at) }}</td>
          <td><button v-if="canManage()" class="link" @click="revoke(inv)">Отозвать</button></td>
        </tr>
      </table>
    </template>
  </section>
</template>
