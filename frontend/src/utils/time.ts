export function parseServerTime(value?: string | null): Date | null {
  if (!value) return null
  const text = String(value).trim()
  if (!text) return null
  const normalized = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?$/.test(text)
    ? `${text}Z`
    : text
  const date = new Date(normalized)
  return Number.isFinite(date.getTime()) ? date : null
}

export function formatMessageTime(value?: string): string {
  const date = parseServerTime(value)
  if (!date) return ''
  const now = new Date()
  const sameDay =
    date.getFullYear() === now.getFullYear()
    && date.getMonth() === now.getMonth()
    && date.getDate() === now.getDate()
  return new Intl.DateTimeFormat('zh-CN', sameDay
    ? { hour: '2-digit', minute: '2-digit', hour12: false }
    : { month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit', hour12: false },
  ).format(date)
}

export function age(value?: string | null, nowMs: number = Date.now()): string {
  const date = parseServerTime(value)
  if (!date) return '刚刚'
  const delta = Math.max(0, nowMs - date.getTime())
  const minutes = Math.floor(delta / 60_000)
  if (minutes < 1) return '刚刚'
  if (minutes < 60) return `${minutes}分钟前`
  const hours = Math.floor(minutes / 60)
  if (hours < 24) return `${hours}小时前`
  const days = Math.floor(hours / 24)
  if (days < 7) return days === 1 ? '昨天' : `${days}天前`
  const weeks = Math.floor(days / 7)
  if (weeks < 5) return `${weeks}周前`
  return new Intl.DateTimeFormat('zh-CN', { month: 'numeric', day: 'numeric' }).format(date)
}

export function groupLabel(value?: string | null, now: Date = new Date()): string {
  const date = parseServerTime(value)
  if (!date) return '今天'
  const start = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime()
  const time = date.getTime()
  if (time >= start) return '今天'
  if (time >= start - 86_400_000) return '昨天'
  return '更早'
}
