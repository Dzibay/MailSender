import { createRouter, createWebHistory } from 'vue-router'
import HomeView from '../views/HomeView.vue'
import { getSession } from '../composables/useSession'

const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/', name: 'home', component: HomeView },
    { path: '/login', name: 'login', component: () => import('../views/LoginView.vue') },
    { path: '/cabinet', name: 'cabinet', component: () => import('../views/CabinetView.vue'), meta: { auth: true, shell: true } },
    { path: '/admin-panel', name: 'admin', component: () => import('../views/AdminView.vue'), meta: { shell: true } },
    { path: '/invite/:token', name: 'invite', component: () => import('../views/InviteView.vue') },
    { path: '/u/:token', name: 'unsubscribe', component: () => import('../views/UnsubscribeView.vue') },
    { path: '/:pathMatch(.*)*', redirect: '/' },
  ],
  scrollBehavior: (to, _from, saved) => saved || { top: 0 },
})

router.beforeEach((to) => {
  if (to.meta.auth && !getSession()) return { name: 'login', query: { next: to.fullPath } }
})

export default router
