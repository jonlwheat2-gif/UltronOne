export function capabilityText(value: boolean | null | undefined): string {
  if (value === null || value === undefined) return 'Unknown'
  return value ? 'Yes' : 'No'
}

/** Keep saved priority, remove stale/duplicate IDs, then append creation order. */
export function completeProviderOrder(saved: string[], providers: Array<{ id: string }>): string[] {
  const known = new Set(providers.map((provider) => provider.id))
  const result: string[] = []
  const seen = new Set<string>()
  for (const id of [...saved, ...providers.map((provider) => provider.id)]) {
    if (!known.has(id) || seen.has(id)) continue
    seen.add(id)
    result.push(id)
  }
  return result
}
