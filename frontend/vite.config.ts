import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import { fileURLToPath } from 'node:url'
import {
  validateViteDevelopmentEnvironment,
  viteAllowedHosts,
  viteDevelopmentHost,
  viteListenPort,
  vitePreviewPort,
  viteProxyTarget,
} from './src/runtimeConfig.mjs'

const htmlEntry = (name: string) => fileURLToPath(new URL(name, import.meta.url))
const developmentHost = viteDevelopmentHost(process.env)
const allowedHosts = viteAllowedHosts(process.env)
const apiToken = (process.env.ULTRON_API_TOKEN || '').trim()
validateViteDevelopmentEnvironment(process.env)
const proxyHeaders = apiToken ? { Authorization: `Bearer ${apiToken}` } : {}
const backendProxy = viteProxyTarget(process.env)
const runtimeProxy = {
  '/api': {
    target: backendProxy.target,
    changeOrigin: true,
    headers: proxyHeaders,
  },
  '/ws': {
    target: backendProxy.webSocketTarget,
    ws: true,
    changeOrigin: true,
    headers: proxyHeaders,
  },
}

export default defineConfig({
  plugins: [react()],
  server: {
    host: developmentHost,
    port: viteListenPort(process.env),
    strictPort: true,
    allowedHosts,
    proxy: runtimeProxy,
  },
  preview: {
    host: developmentHost,
    port: vitePreviewPort(process.env),
    strictPort: true,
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
