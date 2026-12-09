<script setup>
import { RouterLink } from 'vue-router'
</script>

<template>
  <section class="hero">
    <h1>Доставка писем для ваших проектов</h1>
    <p class="muted">
      Транзакционные письма и рассылки через SMTP и HTTP API. Домены с SPF, DKIM и DMARC,
      журнал каждого письма, отказы, жалобы и отписки — в одном кабинете.
    </p>
    <RouterLink to="/login" class="btn">Войти в кабинет</RouterLink>
  </section>
</template>
