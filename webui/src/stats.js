export function versionCount(versions, version) {
  if (!versions || typeof versions !== 'object') return 0
  const raw = String(version || '').replace(/^v/i, '')
  if (!raw) return 0
  const value = versions[`v${raw}`] ?? versions[raw]
  const count = Number(value)
  return Number.isFinite(count) ? count : 0
}
