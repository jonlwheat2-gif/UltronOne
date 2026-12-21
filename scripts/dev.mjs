import { spawn } from 'node:child_process'
import { existsSync } from 'node:fs'
import { resolve } from 'node:path'
import process from 'node:process'
import { developmentRuntimeEnvironment } from '../frontend/src/runtimeConfig.mjs'

const root = resolve(import.meta.dirname, '..')
const runtimeOnly = process.argv.includes('--runtime-only')
const windows = process.platform === 'win32'
const bundledPython = resolve(root, windows ? '.venv/Scripts/python.exe' : '.venv/bin/python')
const python = process.env.ULTRON_PYTHON || (existsSync(bundledPython) ? bundledPython : (windows ? 'python' : 'python3'))
const children = []
let shuttingDown = false

function launch(command, args, options = {}) {
  const child = spawn(command, args, {
    cwd: root,
    stdio: 'inherit',
    env: { ...process.env, ...options.env },
    shell: false,
  })
  children.push(child)
  child.on('error', (error) => {
    console.error(`[ultron] Could not launch ${command}: ${error.message}`)
    shutdown(1)
  })
  child.on('exit', (code, signal) => {
    if (!shuttingDown && code !== 0) {
      console.error(`[ultron] ${command} exited (${signal || code}); stopping the development cluster.`)
      shutdown(code || 1)
    }
  })
  return child
}

function shutdown(code = 0) {
  if (shuttingDown) return
  shuttingDown = true
  for (const child of children) {
    if (child.exitCode === null && child.signalCode === null) child.kill('SIGTERM')
  }
  setTimeout(() => process.exit(code), 150).unref()
}

const { runtimeEnv } = developmentRuntimeEnvironment(process.env, runtimeOnly)

launch(python, ['-m', 'backend'], { env: runtimeEnv })
if (!runtimeOnly) {
  const npm = windows ? 'npm.cmd' : 'npm'
  launch(npm, ['--prefix', 'frontend', 'run', 'dev'], { env: runtimeEnv })
}

process.on('SIGINT', () => shutdown(0))
process.on('SIGTERM', () => shutdown(0))
process.on('exit', () => {
  for (const child of children) {
    if (child.exitCode === null && child.signalCode === null) child.kill('SIGTERM')
  }
})
