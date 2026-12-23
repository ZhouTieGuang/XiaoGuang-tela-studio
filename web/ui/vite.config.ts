import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'
import { fileURLToPath, URL } from 'node:url'

// 构建产物输出到 web/app/，由 tela-studio.py 以 /app/ 路径托管；首页 / 指向 app/index.html
export default defineConfig({
  base: '/app/',
  plugins: [vue()],
  resolve: {
    alias: { '@': fileURLToPath(new URL('./src', import.meta.url)) },
  },
  build: {
    outDir: '../app',
    emptyOutDir: true,
    target: 'es2020',
    chunkSizeWarningLimit: 1600,
  },
  server: {
    port: 5173,
    proxy: {
      '/__studio': 'http://127.0.0.1:8770',
      '/v1': 'http://127.0.0.1:8770',
      '/health': 'http://127.0.0.1:8770',
    },
  },
})