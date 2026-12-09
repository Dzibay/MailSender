import { computed, ref } from 'vue'

// Две независимые сессии: кабинет клиента и админка владельца.
function makeSession(key) {
  const session = ref(localStorage.getItem(key) || '')
  const set = (value) => {
    session.value = value || ''
    if (value) localStorage.setItem(key, value)
    else localStorage.removeItem(key)
  }
  return { session, set }
}

const web = makeSession('mailsender-session')
const admin = makeSession('mailsender-admin')

export const getSession = () => web.session.value
export const setSession = web.set
export const clearSession = () => web.set('')
export function useSession() {
  return { session: web.session, isLoggedIn: computed(() => Boolean(web.session.value)), setSession, clearSession }
}

export const getAdminSession = () => admin.session.value
export const setAdminSession = admin.set
export const clearAdminSession = () => admin.set('')
export function useAdminSession() {
  return { isAdmin: computed(() => Boolean(admin.session.value)), setAdminSession, clearAdminSession }
}
