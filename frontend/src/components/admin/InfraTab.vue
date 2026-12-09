<script setup>
import { onMounted, reactive } from 'vue'
import { adminApi } from '../../api/admin'
import { useAsync } from '../../composables/useAsync'

const infra = useAsync(() => adminApi.infra())
const action = useAsync((fn) => fn())
const node = reactive({ name: '', api_url: '' })
const ip = reactive({ ip: '', node_id: '', pool: 'transactional', ptr_name: '', status: 'warmup', weight: 100 })

onMounted(infra.run)

async function saveNode() {
  if (await action.run(() => adminApi.saveNode(node))) {
    Object.assign(node, { name: '', api_url: '' })
    infra.run()
  }
}
async function toggleNode(n) {
  if (await action.run(() => adminApi.setNodeEnabled(n.id, !n.enabled))) infra.run()
}
async function saveIp() {
  const payload = { ...ip, node_id: ip.node_id ? Number(ip.node_id) : null, weight: Number(ip.weight) }
  if (await action.run(() => adminApi.saveIp(payload))) {
    Object.assign(ip, { ip: '', ptr_name: '', weight: 100 })
    infra.run()
  }
}
function editIp(row) {
  const n = infra.data.value.nodes.find((x) => x.name === row.node)
  Object.assign(ip, { ip: row.ip, node_id: n?.id ?? '', pool: row.pool, ptr_name: row.ptr_name, status: row.status, weight: row.weight })
}

const IP_STATUS = { warmup: 'прогрев', active: 'в работе', paused: 'пауза', retired: 'выведен' }
const fmt = (d) => (d ? new Date(d).toLocaleString('ru-RU') : '—')
// узел «живой», если заходил за настройками в последние 3 минуты
const alive = (n) => n.last_seen_at && Date.now() - new Date(n.last_seen_at).getTime() < 180_000
</script>

<template>
  <p v-if="action.error.value" class="error">{{ action.error.value }}</p>
  <template v-if="infra.data.value">
    <h2>Почтовые узлы</h2>
    <form class="card row wrap" @submit.prevent="saveNode">
      <input v-model="node.name" placeholder="mta1" required pattern="[a-z0-9-]{1,40}" />
      <input v-model="node.api_url" placeholder="https://mta1.pochtar.org:8443" required class="grow" />
      <button class="btn" :disabled="action.loading.value">Сохранить узел</button>
    </form>
    <p v-if="!infra.data.value.nodes.length" class="muted">Узлов нет. Пока их нет, backend отправляет на MTA_API_URL из .env.</p>
    <table v-else>
      <tr><th>Узел</th><th>Адрес</th><th>Связь</th><th>Версия</th><th></th></tr>
      <tr v-for="n in infra.data.value.nodes" :key="n.id" :class="{ off: !n.enabled }">
        <td><b>{{ n.name }}</b></td>
        <td><code>{{ n.api_url }}</code></td>
        <td><span class="badge" :class="alive(n) ? 'delivered' : 'failed'">{{ alive(n) ? 'на связи' : 'нет связи' }}</span>
          <div class="muted small">{{ fmt(n.last_seen_at) }}</div></td>
        <td class="small">{{ n.version || '—' }}</td>
        <td><button class="link" @click="toggleNode(n)">{{ n.enabled ? 'Выключить' : 'Включить' }}</button></td>
      </tr>
    </table>

    <h2>IP-адреса</h2>
    <form class="card row wrap" @submit.prevent="saveIp">
      <input v-model="ip.ip" placeholder="IP" required />
      <select v-model="ip.node_id">
        <option value="">Узел</option>
        <option v-for="n in infra.data.value.nodes" :key="n.id" :value="n.id">{{ n.name }}</option>
      </select>
      <select v-model="ip.pool">
        <option v-for="p in infra.data.value.pools" :key="p.id" :value="p.name">{{ p.name }}</option>
      </select>
      <input v-model="ip.ptr_name" placeholder="PTR: mta1.pochtar.org" />
      <select v-model="ip.status">
        <option v-for="(label, key) in IP_STATUS" :key="key" :value="key">{{ label }}</option>
      </select>
      <label class="inline">вес <input v-model="ip.weight" type="number" min="1" max="1000" class="short" /></label>
      <button class="btn" :disabled="action.loading.value">Сохранить IP</button>
    </form>
    <p v-if="!infra.data.value.ips.length" class="muted">IP нет — письма будут ждать в очереди, пока в пуле не появится адрес.</p>
    <table v-else>
      <tr><th>IP</th><th>PTR</th><th>Узел</th><th>Пул</th><th>Статус</th><th>Вес</th><th>Прогрев с</th><th></th></tr>
      <tr v-for="a in infra.data.value.ips" :key="a.id" :class="{ off: a.status === 'retired' }">
        <td><code>{{ a.ip }}</code></td><td>{{ a.ptr_name || '—' }}</td><td>{{ a.node || '—' }}</td><td>{{ a.pool }}</td>
        <td>{{ IP_STATUS[a.status] }}</td><td>{{ a.weight }}</td>
        <td class="small">{{ a.warmup_started_at ? new Date(a.warmup_started_at).toLocaleDateString('ru-RU') : '—' }}</td>
        <td><button class="link" @click="editIp(a)">Изменить</button></td>
      </tr>
    </table>
    <p class="muted small">Пулы: transactional — коды входа и уведомления, bulk — рассылки. Новый IP ставьте в «прогрев» с малым весом.</p>
  </template>
</template>
