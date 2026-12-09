<script setup>
import { computed } from 'vue'
import { RouterLink, RouterView, useRoute } from 'vue-router'
import Logo from './components/ui/Logo.vue'
import { useSession } from './composables/useSession'

const { isLoggedIn } = useSession()
const route = useRoute()
// кабинет и админка рисуют своё боковое меню — верхняя панель только у публичных страниц
const bare = computed(() => !!route.meta.shell)
</script>

<template>
  <RouterView v-if="bare" />
  <template v-else>
    <header class="topbar">
      <RouterLink to="/" class="brand"><Logo :size="30" tile />Почтарь</RouterLink>
      <nav>
        <RouterLink v-if="isLoggedIn" to="/cabinet" class="btn sm">Кабинет</RouterLink>
        <template v-else>
          <RouterLink to="/login">Вход</RouterLink>
          <RouterLink :to="{ path: '/login', query: { mode: 'register' } }" class="btn sm">Регистрация</RouterLink>
        </template>
      </nav>
    </header>
    <main class="page">
      <RouterView />
    </main>
  </template>
</template>
