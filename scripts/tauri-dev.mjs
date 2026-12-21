import { spawn } from 'node:child_process'
import { randomBytes } from 'node:crypto'
import { existsSync } from 'node:fs'
import { resolve } from 'node:path'
import process from 'node:process'
import { validateNativeDevelopmentEnvironment } from '../frontend/src/runtimeConfig.mjs'

const root = resolve(import.meta.dirname, '..')
validateNativeDevelopmentEnvironment(process.env)
const cli = resolve(root, 'node_modules/@tauri-apps/cli/tauri.js')
if (!existsSync(cli)) {
  console.error('[ultron] Tauri CLI is missing. Run npm ci first.')
  process.exit(1)
}
const token = (process.env.ULTRON_API_TOKEN || '').trim() || randomBytes(32).toString('hex')
if (token.length < 32) {
  console.error('[ultron] ULTRON_API_TOKEN must contain at least 32 characters for native development.')
  process.exit(1)
}

// One per-launch token is shared by the backend, Vite proxy, and Rust dev state.
// It is never printed or placed in command-line arguments. Packaged builds ignore
// this environment and generate their own token in Rust.
const child = spawn(process.execPath, [cli, 'dev', ...process.argv.slice(2)], {
  cwd: root,
  stdio: 'inherit',
  shell: false,
  env: {
    ...process.env,
    ULTRON_API_TOKEN: token,
    ULTRON_NATIVE_SHELL: '1',
  },
})
child.on('error', (error) => {
  console.error(`[ultron] Could not launch Tauri: ${error.message}`)
  process.exit(1)
})
child.on('exit', (code, signal) => {
  process.exit(code ?? (signal ? 1 : 0))
})
for (const signal of ['SIGINT', 'SIGTERM']) {
  process.on(signal, () => child.kill(signal))
}
