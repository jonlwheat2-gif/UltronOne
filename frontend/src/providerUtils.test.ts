import { describe, expect, it } from 'vitest'
import { capabilityText, completeProviderOrder } from './providerUtils'

describe('provider capability presentation', () => {
  it('distinguishes explicit support, explicit absence, and missing evidence', () => {
    expect(capabilityText(true)).toBe('Yes')
    expect(capabilityText(false)).toBe('No')
    expect(capabilityText(null)).toBe('Unknown')
    expect(capabilityText(undefined)).toBe('Unknown')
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
