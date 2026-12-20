import { describe, expect, it } from 'vitest'
import { capabilityText, completeProviderOrder, formatBytes } from './providerUtils'

describe('provider capability presentation', () => {
  it('distinguishes explicit support, explicit absence, and missing evidence', () => {
    expect(capabilityText(true)).toBe('Yes')
    expect(capabilityText(false)).toBe('No')
    expect(capabilityText(null)).toBe('Unknown')
    expect(capabilityText(undefined)).toBe('Unknown')
  })
})

describe('local model byte metadata', () => {
  it('formats endpoint-reported bytes without guessing missing values', () => {
    expect(formatBytes(0)).toBe('0 B')
    expect(formatBytes(512)).toBe('512 B')
    expect(formatBytes(1024)).toBe('1.0 KiB')
    expect(formatBytes(1536)).toBe('1.5 KiB')
    expect(formatBytes(1048576)).toBe('1.0 MiB')
  })

  it('keeps missing and invalid sizes unknown', () => {
    expect(formatBytes(null)).toBe('Unknown')
    expect(formatBytes(undefined)).toBe('Unknown')
    expect(formatBytes(Number.NaN)).toBe('Unknown')
    expect(formatBytes(Number.POSITIVE_INFINITY)).toBe('Unknown')
    expect(formatBytes(-1)).toBe('Unknown')
  })
})

describe('provider route order', () => {
  const providers = [{ id: 'first' }, { id: 'second' }, { id: 'third' }]

  it('preserves saved priority and appends unspecified providers in creation order', () => {
    expect(completeProviderOrder(['third', 'first'], providers)).toEqual(['third', 'first', 'second'])
  })

  it('removes stale and duplicate IDs without dropping configured providers', () => {
    expect(completeProviderOrder(['deleted', 'second', 'second'], providers)).toEqual(['second', 'first', 'third'])
  })

  it('handles empty routing state deterministically', () => {
    expect(completeProviderOrder([], providers)).toEqual(['first', 'second', 'third'])
    expect(completeProviderOrder([], [])).toEqual([])
  })
})
