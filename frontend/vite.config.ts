import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import { fileURLToPath } from 'node:url'

const htmlEntry = (name: string) => fileURLToPath(new URL(name, import.meta.url))
const developmentHost = process.env.ULTRON_DEV_HOST || '127.0.0.1'
const allowedHosts = process.env.ULTRON_VITE_ALLOWED_HOSTS
  ?.split(',')
  .map((host) => host.trim())
  .filter(Boolean) || ['localhost', '127.0.0.1']
const apiToken = process.env.ULTRON_API_TOKEN || ''
const loopbackDevelopment = ['127.0.0.1', 'localhost', '::1'].includes(developmentHost)
if (!loopbackDevelopment && (!apiToken || !process.env.ULTRON_VITE_ALLOWED_HOSTS || !process.env.ULTRON_CORS_ORIGINS)) {
  throw new Error('Non-loopback Vite hosting requires ULTRON_API_TOKEN, ULTRON_VITE_ALLOWED_HOSTS, and ULTRON_CORS_ORIGINS.')
}
const proxyHeaders = apiToken ? { Authorization: `Bearer ${apiToken}` } : {}
const runtimeProxy = {
  '/api': {
    target: 'http://127.0.0.1:8765',
    changeOrigin: true,
    headers: proxyHeaders,
  },
  '/ws': {
    target: 'ws://127.0.0.1:8765',
    ws: true,
    changeOrigin: true,
    headers: proxyHeaders,
  },
}

export default defineConfig({
  plugins: [react()],
  server: {
    host: developmentHost,
    port: 5173,
    strictPort: true,
    allowedHosts,
    proxy: runtimeProxy,
  },
  preview: {
    host: developmentHost,
    allowedHosts,
    proxy: runtimeProxy,
  },
  build: {
    rollupOptions: {
      input: {
        main: htmlEntry('index.html'),
        hud: htmlEntry('hud.html'),
      },
      output: {
        manualChunks: {
          'react-vendor': ['react', 'react-dom'],
          markdown: ['react-markdown', 'remark-gfm'],
          native: ['@tauri-apps/api'],
        },
      },
    },
  },
})
