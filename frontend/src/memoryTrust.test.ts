import { describe, expect, it } from 'vitest'
import { memoryReviewPhrase, memoryTrustClass, memoryTrustLabel } from './memoryTrust'

describe('memory trust presentation', () => {
  it('distinguishes trusted, pending, and quarantined rows', () => {
    expect(memoryTrustLabel('trusted')).toBe('Trusted for model recall')
    expect(memoryTrustLabel('auto')).toBe('Pending user review')
    expect(memoryTrustLabel('untrusted')).toBe('Quarantined')
  })

  it('fails closed for unknown future tiers', () => {
    expect(memoryTrustLabel('future-tier')).toBe('Unknown trust — recall blocked')
    expect(memoryTrustClass('future-tier')).toBe('unknown')
    expect(memoryTrustClass('trusted')).toBe('trusted')
  })

  it('uses exact typed phrases for each review action', () => {
    expect(memoryReviewPhrase('trusted')).toBe('TRUST')
    expect(memoryReviewPhrase('untrusted')).toBe('QUARANTINE')
    expect(memoryReviewPhrase('document')).toBe('TRUST DOCUMENT')
  })
})
