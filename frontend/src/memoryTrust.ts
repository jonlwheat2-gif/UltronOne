export function memoryTrustLabel(trust: string) {
  if (trust === 'trusted') return 'Trusted for model recall'
  if (trust === 'auto') return 'Pending user review'
  if (trust === 'untrusted') return 'Quarantined'
  return 'Unknown trust — recall blocked'
}

export function memoryTrustClass(trust: string) {
  return ['trusted', 'auto', 'untrusted'].includes(trust) ? trust : 'unknown'
}

export function memoryReviewPhrase(target: 'trusted' | 'untrusted' | 'document') {
  if (target === 'trusted') return 'TRUST'
  if (target === 'untrusted') return 'QUARANTINE'
  return 'TRUST DOCUMENT'
}
