// API_PROXY=https://prod чтобы смотреть фронт с живыми данными
import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'

const proxy = { target: process.env.API_PROXY || 'http://127.0.0.1:8000', changeOrigin: true, secure: true }

export default defineConfig({
  plugins: [vue()],
  server: { host: true, port: 5173, strictPort: true, proxy: { '/api': proxy } },
})
