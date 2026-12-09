import { createApp } from 'vue'
import '@fontsource-variable/inter'
import App from './App.vue'
import router from './router'
import './styles/site.css'

// После выкладки старая вкладка просит куски сборки, которых уже нет (404). Перезагружаем страницу
// один раз — она получит новую сборку. Метка в sessionStorage не даёт уйти в бесконечный цикл.
const RELOAD_KEY = 'pochtar:chunk-reload'
function reloadOnce(to) {
  const last = Number(sessionStorage.getItem(RELOAD_KEY) || 0)
  if (Date.now() - last < 30_000) return false
  sessionStorage.setItem(RELOAD_KEY, String(Date.now()))
  if (to) window.location.assign(to)
  else window.location.reload()
  return true
}
window.addEventListener('vite:preloadError', (event) => {
  if (reloadOnce()) event.preventDefault()
})
router.onError((err, to) => {
  if (/dynamically imported module|Importing a module script failed|error loading dynamically imported/i.test(String(err?.message))) {
    reloadOnce(to?.fullPath)
  }
})

createApp(App).use(router).mount('#app')
