import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

export default defineConfig({
  plugins: [react()],
  server: {
    host: "192.168.3.191",
    port: 5184,
    proxy: {
      '/ads': {
        target: 'http://k8s-api.patsnap.info',
        changeOrigin: true,
      },
      '/v1': {
        target: 'http://127.0.0.1:8900',
        changeOrigin: true,
      },
      '/health': {
        target: 'http://127.0.0.1:8900',
        changeOrigin: true,
      },
    },
  },
})
