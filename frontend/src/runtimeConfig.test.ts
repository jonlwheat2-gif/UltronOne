import { describe, expect, it } from 'vitest'
import packageJson from '../package.json'
import {
  developmentRuntimeEnvironment,
  runtimePort,
  validateNativeDevelopmentEnvironment,
  validateViteDevelopmentEnvironment,
  viteAllowedHosts,
  viteDevelopmentHost,
  viteListenPort,
  vitePreviewPort,
  viteProxyTarget,
} from './runtimeConfig.mjs'

describe('loopback development scripts', () => {
  it('does not override Vite loopback hosts with a public bind', () => {
    expect(packageJson.scripts.dev).toBe('vite')
    expect(packageJson.scripts.preview).toBe('vite preview')
    expect(packageJson.scripts.dev).not.toContain('0.0.0.0')
    expect(packageJson.scripts.preview).not.toContain('0.0.0.0')
  })
})

describe('runtime listener configuration', () => {
  it('preserves loopback backend and Vite defaults', () => {
    expect(viteProxyTarget({})).toEqual({
      host: '127.0.0.1',
      port: 8765,
      target: 'http://127.0.0.1:8765',
      webSocketTarget: 'ws://127.0.0.1:8765',
    })
    expect(viteListenPort({})).toBe(5173)
    expect(vitePreviewPort({})).toBe(4173)
    expect(viteDevelopmentHost({})).toBe('127.0.0.1')
    expect(viteAllowedHosts({ ULTRON_VITE_ALLOWED_HOSTS: ' , ' })).toEqual(['localhost', '127.0.0.1', '::1'])
    expect(runtimePort('  ', 8765)).toBe(8765)
  })

  it('propagates a custom loopback host and port to HTTP and WebSocket proxies', () => {
    expect(viteProxyTarget({ ULTRON_HOST: 'localhost', ULTRON_PORT: '9876' })).toMatchObject({
      host: 'localhost',
      port: 9876,
      target: 'http://localhost:9876',
      webSocketTarget: 'ws://localhost:9876',
    })
    expect(viteProxyTarget({ ULTRON_HOST: '::1', ULTRON_PORT: '9999' })).toMatchObject({
      target: 'http://[::1]:9999',
      webSocketTarget: 'ws://[::1]:9999',
    })
    expect(viteListenPort({ ULTRON_VITE_PORT: '5174' })).toBe(5174)
    expect(vitePreviewPort({ ULTRON_VITE_PREVIEW_PORT: '4174' })).toBe(4174)
  })

  it.each(['0', '65536', '-1', '12.5', '8e3', '+8765', '１２', 'abc'])(
    'rejects invalid port %s instead of silently choosing another listener',
    value => {
      expect(() => runtimePort(value, 8765, 'ULTRON_PORT')).toThrow('ULTRON_PORT must be an integer from 1 to 65535')
    },
  )

  it.each(['0.0.0.0', '192.168.1.20', 'assistant.example.com'])(
    'refuses non-loopback Vite proxy target %s even when credentials are present',
    host => {
      expect(() => viteProxyTarget({
        ULTRON_HOST: host,
        ULTRON_API_TOKEN: 'x'.repeat(32),
        ULTRON_ALLOWED_HOSTS: host,
      })).toThrow('proxy only supports a loopback ULTRON_HOST')
    },
  )

  it('gives backend and Vite children the same custom listener settings', () => {
    const { runtimeEnv } = developmentRuntimeEnvironment({
      ULTRON_HOST: 'localhost',
      ULTRON_PORT: '9876',
      ULTRON_DEV_HOST: '127.0.0.1',
      ULTRON_VITE_PORT: '5174',
      ULTRON_VITE_PREVIEW_PORT: '4174',
      ULTRON_CORS_ORIGINS: 'https://approved.example, http://localhost:5174',
    })
    expect(runtimeEnv).toMatchObject({
      ULTRON_HOST: 'localhost',
      ULTRON_PORT: '9876',
      ULTRON_DEV_HOST: '127.0.0.1',
      ULTRON_VITE_PORT: '5174',
      ULTRON_VITE_PREVIEW_PORT: '4174',
    })
    const origins = runtimeEnv.ULTRON_CORS_ORIGINS.split(',')
    expect(origins).toContain('http://localhost:5174')
    expect(origins).toContain('http://127.0.0.1:5174')
    expect(origins).toContain('http://[::1]:5174')
    expect(origins).toContain('http://localhost:4174')
    expect(origins).toContain('http://127.0.0.1:4174')
    expect(origins).toContain('https://approved.example')
    expect(origins.filter(origin => origin === 'http://localhost:5174')).toHaveLength(1)
  })

  it('fails closed for non-loopback Vite and accepts only explicit strong configuration', () => {
    const host = 'assistant.example.com'
    expect(() => validateViteDevelopmentEnvironment({
      ULTRON_DEV_HOST: host,
      ULTRON_API_TOKEN: 'short',
      ULTRON_VITE_ALLOWED_HOSTS: host,
      ULTRON_CORS_ORIGINS: 'https://assistant.example.com',
    })).toThrow('at least 32 characters')
    expect(() => validateViteDevelopmentEnvironment({
      ULTRON_DEV_HOST: host,
      ULTRON_API_TOKEN: ` ${'x'.repeat(32)} `,
      ULTRON_VITE_ALLOWED_HOSTS: host,
      ULTRON_CORS_ORIGINS: 'https://assistant.example.com',
    })).not.toThrow()
    expect(() => validateViteDevelopmentEnvironment({ ULTRON_DEV_HOST: host })).toThrow('Non-loopback Vite hosting')
    expect(() => validateViteDevelopmentEnvironment({})).not.toThrow()
  })

  it('rejects native development listener overrides instead of silently mismatching Rust and Vite', () => {
    expect(() => validateNativeDevelopmentEnvironment({})).not.toThrow()
    expect(() => validateNativeDevelopmentEnvironment({
      ULTRON_HOST: '127.0.0.1',
      ULTRON_PORT: '8765',
      ULTRON_DEV_HOST: '127.0.0.1',
      ULTRON_VITE_PORT: '5173',
    })).not.toThrow()
    expect(() => validateNativeDevelopmentEnvironment({
      ULTRON_PORT: '9876',
      ULTRON_VITE_PORT: '5174',
    })).toThrow('ULTRON_PORT, ULTRON_VITE_PORT')
  })

  it('rejects a remote full-cluster proxy but leaves runtime-only validation to the backend', () => {
    const env = { ULTRON_HOST: '0.0.0.0', ULTRON_PORT: '9876' }
    expect(() => developmentRuntimeEnvironment(env)).toThrow('proxy only supports a loopback')
    expect(developmentRuntimeEnvironment(env, true).runtimeEnv).toMatchObject({
      ULTRON_HOST: '0.0.0.0',
      ULTRON_PORT: '9876',
    })
  })
})
