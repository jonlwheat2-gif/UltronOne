import { spawnSync } from 'node:child_process'
import { existsSync } from 'node:fs'
import { resolve } from 'node:path'
import process from 'node:process'

const root = resolve(import.meta.dirname, '..')
const windows = process.platform === 'win32'
const bundled = resolve(root, windows ? '.venv/Scripts/python.exe' : '.venv/bin/python')
const python = process.env.ULTRON_PYTHON || (existsSync(bundled) ? bundled : (windows ? 'python' : 'python3'))
const result = spawnSync(python, process.argv.slice(2), {
  cwd: root,
  env: process.env,
  stdio: 'inherit',
  shell: false,
})
if (result.error) {
  console.error(`[ultron] Could not run ${python}: ${result.error.message}`)
  process.exit(1)
}
process.exit(result.status ?? 1)
