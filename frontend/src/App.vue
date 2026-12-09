<script setup>
import { RouterLink, RouterView } from 'vue-router'
import { useSession } from './composables/useSession'

const { isLoggedIn } = useSession()
</script>

<template>
  <header class="topbar">
    <RouterLink to="/" class="brand">Почтарь</RouterLink>
    <nav>
      <RouterLink v-if="isLoggedIn" to="/cabinet">Кабинет</RouterLink>
      <RouterLink v-else to="/login">Вход</RouterLink>
    </nav>
  </header>
  <main class="page">
    <RouterView />
  </main>
</template>
