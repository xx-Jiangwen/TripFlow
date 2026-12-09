export function safeHref(raw: unknown): string | null {
  if (typeof raw !== 'string' || !raw.trim()) return null
  try {
    const url = new URL(raw, window.location.origin)
    return ['http:', 'https:'].includes(url.protocol) ? raw : null
  } catch {
    return null
  }
}

export function humanValue(value: unknown): string {
  if (value == null) return '未填写'
  if (typeof value === 'string') return value
  if (Array.isArray(value)) return value.map(humanValue).join('、')
  if (typeof value === 'object') {
    return Object.entries(value as Record<string, unknown>)
      .map(([key, item]) => `${key}：${humanValue(item)}`)
      .join('；')
  }
  return String(value)
}
