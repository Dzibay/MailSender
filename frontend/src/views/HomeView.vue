<script setup>
import { RouterLink } from 'vue-router'
import Icon from '../components/ui/Icon.vue'

const FEATURES = [
  { icon: 'mail', title: 'SMTP и HTTP API', text: 'Подключение за пять минут: ключ, адрес сервера — и письма уходят.' },
  { icon: 'shield', title: 'Доходит во «Входящие»', text: 'SPF, DKIM и DMARC, прогретые IP, проверка писем перед рассылкой.' },
  { icon: 'chart', title: 'Видно каждое письмо', text: 'Доставка, отказы, жалобы, открытия и клики — по каждому получателю.' },
  { icon: 'template', title: 'Шаблоны с версиями', text: 'Переменные, предпросмотр, откат к любой версии, отправка в лучшее время.' },
]
</script>

<template>
  <section class="hero">
    <span class="badge info">Почта для ваших проектов</span>
    <h1>Письма, которые доходят</h1>
    <p>
      Транзакционные письма и рассылки через SMTP и HTTP API. Домены, журнал каждого письма,
      отказы, жалобы и отписки — в одном понятном кабинете.
    </p>
    <div class="row wrap">
      <RouterLink :to="{ path: '/login', query: { mode: 'register' } }" class="btn">Начать бесплатно</RouterLink>
      <RouterLink to="/login" class="btn ghost">Войти в кабинет</RouterLink>
    </div>
  </section>
  <div class="grid features">
    <div v-for="f in FEATURES" :key="f.title" class="card">
      <span class="feat-ico"><Icon :name="f.icon" :size="20" /></span>
      <h3>{{ f.title }}</h3>
      <p class="muted small">{{ f.text }}</p>
    </div>
  </div>
</template>

<style scoped>
.hero h1 { margin-top: 14px; }
.features { grid-template-columns: repeat(auto-fill, minmax(230px, 1fr)); }
.feat-ico { display: inline-flex; width: 38px; height: 38px; border-radius: 10px; align-items: center; justify-content: center; background: var(--accent-soft); color: var(--accent); margin-bottom: 10px; }
</style>
