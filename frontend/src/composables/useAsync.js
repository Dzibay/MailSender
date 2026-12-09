import { ref } from 'vue'
import { errorText } from '../api/http'

// const { data, loading, error, run } = useAsync(() => webApi.me()); onMounted(run)
export function useAsync(fn) {
  const data = ref(null)
  const loading = ref(false)
  const error = ref('')
  async function run(...args) {
    loading.value = true
    error.value = ''
    try {
      data.value = await fn(...args)
      return data.value
    } catch (e) {
      error.value = errorText(e)
      return null
    } finally {
      loading.value = false
    }
  }
  return { data, loading, error, run }
}
