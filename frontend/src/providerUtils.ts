export function capabilityText(value: boolean | null | undefined): string {
  if (value === null || value === undefined) return 'Unknown'
  return value ? 'Yes' : 'No'
}

/** Format endpoint-reported sizes while preserving missing/invalid values as unknown. */
export function formatBytes(value: number | null | undefined): string {
  if (typeof value !== 'number' || !Number.isFinite(value) || value < 0) return 'Unknown'
  if (value === 0) return '0 B'
  const units = ['B', 'KiB', 'MiB', 'GiB', 'TiB', 'PiB']
  let amount = value
  let unit = 0
  while (amount >= 1024 && unit < units.length - 1) {
    amount /= 1024
    unit += 1
  }
  const digits = unit === 0 || amount >= 10 ? 0 : 1
  return `${amount.toFixed(digits)} ${units[unit]}`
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
