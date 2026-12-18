import { describe, expect, it } from 'vitest'
import packageJson from '../package.json'

describe('loopback development scripts', () => {
  it('does not override Vite loopback hosts with a public bind', () => {
    expect(packageJson.scripts.dev).toBe('vite')
    expect(packageJson.scripts.preview).toBe('vite preview')
    expect(packageJson.scripts.dev).not.toContain('0.0.0.0')
    expect(packageJson.scripts.preview).not.toContain('0.0.0.0')
  })
})
