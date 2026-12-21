export const DEFAULT_BACKEND_PORT = 8765
export const DEFAULT_VITE_PORT = 5173
export const DEFAULT_VITE_PREVIEW_PORT = 4173

export function runtimePort(value, fallback, name = 'port') {
  const raw = value?.trim()
  if (!raw) return fallback
  if (!/^\d+$/.test(raw)) {
    throw new Error(`${name} must be an integer from 1 to 65535`)
  }
  const port = Number(raw)
  if (!Number.isSafeInteger(port) || port < 1 || port > 65535) {
    throw new Error(`${name} must be an integer from 1 to 65535`)
  }
  return port
}

export function viteProxyTarget(env) {
  const host = env.ULTRON_HOST?.trim() || '127.0.0.1'
  if (!['127.0.0.1', 'localhost', '::1'].includes(host.toLowerCase())) {
    throw new Error(
      'The Vite proxy only supports a loopback ULTRON_HOST. Use a loopback backend and explicit approved preview origins; do not proxy to a remote service.',
    )
  }
  const port = runtimePort(env.ULTRON_PORT, DEFAULT_BACKEND_PORT, 'ULTRON_PORT')
  const proxyHost = host.toLowerCase() === '::1' ? '[::1]' : host
  const target = `http://${proxyHost}:${port}`
  return { host, port, target, webSocketTarget: target.replace(/^http:/, 'ws:') }
}

export function viteListenPort(env) {
  return runtimePort(env.ULTRON_VITE_PORT, DEFAULT_VITE_PORT, 'ULTRON_VITE_PORT')
}

export function vitePreviewPort(env) {
  return runtimePort(env.ULTRON_VITE_PREVIEW_PORT, DEFAULT_VITE_PREVIEW_PORT, 'ULTRON_VITE_PREVIEW_PORT')
}

function configuredList(value) {
  return (value || '').split(',').map(item => item.trim()).filter(Boolean)
}

export function viteDevelopmentHost(env) {
  return env.ULTRON_DEV_HOST?.trim() || '127.0.0.1'
}

export function viteAllowedHosts(env) {
  const configured = configuredList(env.ULTRON_VITE_ALLOWED_HOSTS)
  return configured.length ? configured : ['localhost', '127.0.0.1', '::1']
}

export function validateViteDevelopmentEnvironment(env) {
  const host = viteDevelopmentHost(env).toLowerCase()
  const loopback = ['127.0.0.1', 'localhost', '::1'].includes(host)
  const tokenLength = (env.ULTRON_API_TOKEN || '').trim().length
  if (!loopback && (
    tokenLength < 32
    || configuredList(env.ULTRON_VITE_ALLOWED_HOSTS).length === 0
    || configuredList(env.ULTRON_CORS_ORIGINS).length === 0
  )) {
    throw new Error(
      'Non-loopback Vite hosting requires ULTRON_API_TOKEN with at least 32 characters, ULTRON_VITE_ALLOWED_HOSTS, and ULTRON_CORS_ORIGINS.',
    )
  }
}

/** Resolve one normalized environment for both sides of the development cluster. */
export function developmentRuntimeEnvironment(env, runtimeOnly = false) {
  const backendHost = env.ULTRON_HOST?.trim() || '127.0.0.1'
  const backendPort = runtimePort(env.ULTRON_PORT, DEFAULT_BACKEND_PORT, 'ULTRON_PORT')
  // A remote backend is never an implicit Vite proxy target. Runtime-only mode
  // still lets backend/config.py enforce its explicit non-loopback requirements.
  if (!runtimeOnly) {
    viteProxyTarget({ ...env, ULTRON_HOST: backendHost, ULTRON_PORT: String(backendPort) })
  }
  const developmentHost = viteDevelopmentHost(env)
  if (!runtimeOnly) validateViteDevelopmentEnvironment(env)
  const vitePort = viteListenPort(env)
  const previewPort = vitePreviewPort(env)
  const loopbackDevelopment = ['127.0.0.1', 'localhost', '::1'].includes(developmentHost.toLowerCase())
  const localViteOrigins = loopbackDevelopment
    ? [vitePort, previewPort].flatMap(port => [
      `http://localhost:${port}`,
      `http://127.0.0.1:${port}`,
      `http://[::1]:${port}`,
    ])
    : []
  const defaultCorsOrigins = ['http://tauri.localhost', 'https://tauri.localhost', ...localViteOrigins]
  const corsOrigins = [...new Set([...defaultCorsOrigins, ...(env.ULTRON_CORS_ORIGINS || '').split(',')]
    .map(origin => origin.trim())
    .filter(Boolean))].join(',')
  return {
    runtimeEnv: {
      ULTRON_HOST: backendHost,
      ULTRON_PORT: String(backendPort),
      ULTRON_DEV_HOST: developmentHost,
      ULTRON_VITE_PORT: String(vitePort),
      ULTRON_VITE_PREVIEW_PORT: String(previewPort),
      ULTRON_CORS_ORIGINS: corsOrigins,
      PYTHONUNBUFFERED: '1',
    },
  }
}

/** Native dev has a fixed Rust API base and Tauri devUrl; reject silent mismatches. */
export function validateNativeDevelopmentEnvironment(env) {
  const expected = {
    ULTRON_HOST: '127.0.0.1',
    ULTRON_PORT: String(DEFAULT_BACKEND_PORT),
    ULTRON_DEV_HOST: '127.0.0.1',
    ULTRON_VITE_PORT: String(DEFAULT_VITE_PORT),
  }
  const mismatches = Object.entries(expected)
    .filter(([name, value]) => Boolean(env[name]?.trim()) && env[name]?.trim() !== value)
    .map(([name]) => name)
  if (mismatches.length) {
    throw new Error(
      `Native development currently requires its fixed loopback listener settings. Unset or restore ${mismatches.join(', ')}; use npm run dev for custom browser-development ports.`,
    )
  }
}
