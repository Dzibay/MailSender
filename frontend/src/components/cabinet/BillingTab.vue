<script setup>
import { onMounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useAsync } from '../../composables/useAsync'

const props = defineProps({ api: { type: Object, required: true }, canPay: Boolean })
const route = useRoute()
const router = useRouter()

const KIND = { topup: 'пополнение', charge: 'отправка писем', manual: 'корректировка' }
const PAY = { new: 'создан', pending: 'ждёт оплаты', succeeded: 'оплачен', canceled: 'отменён', error: 'ошибка' }

const info = useAsync(() => props.api.billing())
const action = useAsync((fn) => fn())
const amount = ref('')
const notice = ref('')

onMounted(async () => {
  // вернулись со страницы ЮKassa: ?pay=<id>
  const pay = Number(route.query.pay)
  if (pay) {
    const res = await action.run(() => props.api.checkPayment(pay))
    if (res) notice.value = res.status === 'succeeded' ? 'Оплата прошла, баланс пополнен.' : `Платёж: ${PAY[res.status] || res.status}. Если оплатили — баланс обновится в течение нескольких минут.`
    router.replace({ query: { ...route.query, pay: undefined } })
  }
  info.run()
})

async function topup() {
  const res = await action.run(() => props.api.topup(Number(String(amount.value).replace(',', '.'))))
  if (res?.url) window.location.href = res.url
}
const fmt = (d) => (d ? new Date(d).toLocaleString('ru-RU') : '—')
const rub = (v) => `${Number(v || 0).toLocaleString('ru-RU', { maximumFractionDigits: 2 })} ₽`
</script>

<template>
  <div v-if="info.data.value">
    <p v-if="notice" class="notice card">{{ notice }}</p>
    <div class="grid">
      <div class="card stat"><b>{{ rub(info.data.value.balance) }}</b>на балансе</div>
      <div class="card stat">
        <b>{{ info.data.value.tariff_name || 'Бесплатно' }}</b>
        {{ info.data.value.price_per_1000 ? rub(info.data.value.price_per_1000) + ' за 1000 писем' : 'тариф' }}
      </div>
      <div class="card stat"><b>{{ info.data.value.letters_left ?? '∞' }}</b>писем хватит</div>
      <div class="card stat"><b>{{ info.data.value.sent_today }} / {{ info.data.value.daily_limit || '∞' }}</b>писем за сутки / лимит</div>
    </div>
    <p v-if="info.data.value.tariff_description" class="muted">{{ info.data.value.tariff_description }}</p>

    <form v-if="canPay && info.data.value.pay_enabled" class="card row wrap" @submit.prevent="topup">
      <input v-model="amount" inputmode="decimal" :placeholder="`Сумма, от ${info.data.value.topup_min} ₽`" required />
      <button class="btn" :disabled="action.loading.value">Пополнить через ЮKassa</button>
    </form>
    <p v-else-if="canPay" class="muted">Онлайн-оплата пока не подключена — для пополнения напишите нам.</p>
    <p v-if="action.error.value" class="error">{{ action.error.value }}</p>

    <h2>История</h2>
    <p v-if="!info.data.value.ledger.length" class="muted">Операций пока нет.</p>
    <table v-else>
      <tr><th>Когда</th><th>Что</th><th>Сумма</th><th>Писем</th><th></th></tr>
      <tr v-for="l in info.data.value.ledger" :key="l.id">
        <td>{{ fmt(l.updated_at || l.created_at) }}</td><td>{{ KIND[l.kind] || l.kind }}</td>
        <td>{{ rub(l.amount) }}</td><td>{{ l.messages || '' }}</td><td class="small muted">{{ l.note }}</td>
      </tr>
    </table>
    <template v-if="info.data.value.payments.length">
      <h2>Платежи</h2>
      <table>
        <tr v-for="p in info.data.value.payments" :key="p.id">
          <td>{{ fmt(p.created_at) }}</td><td>{{ rub(p.amount) }}</td><td>{{ PAY[p.status] || p.status }}</td>
        </tr>
      </table>
    </template>
  </div>
  <p v-else-if="info.error.value" class="error">{{ info.error.value }}</p>
</template>
