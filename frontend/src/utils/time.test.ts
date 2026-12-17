import { describe, expect, it } from 'vitest'
import { age, formatMessageTime, groupLabel, parseServerTime } from './time'

describe('message timestamps', () => {
  it('renders a local time and tolerates missing or invalid values', () => {
    expect(formatMessageTime('2026-12-10T08:30:00')).toMatch(/\d{2}:\d{2}/)
    expect(formatMessageTime('2026-12-10T08:30:00')).toBe(
      formatMessageTime('2026-12-10T08:30:00Z'),
    )
    expect(formatMessageTime()).toBe('')
    expect(formatMessageTime('not-a-date')).toBe('')
  })

  it('treats naive server timestamps as UTC for age and day grouping', () => {
    const now = new Date(2026, 11, 17, 12, 0, 0)
    const naiveUtc = new Date(now.getTime() - 5_000).toISOString().slice(0, 19)
    expect(parseServerTime(naiveUtc)?.toISOString()).toBe(`${naiveUtc}.000Z`)
    expect(age(naiveUtc, now.getTime())).toBe('刚刚')
    expect(groupLabel(naiveUtc, now)).toBe('今天')
  })

  it('falls back safely for invalid or missing timestamps', () => {
    expect(parseServerTime()).toBeNull()
    expect(parseServerTime('not-a-date')).toBeNull()
    expect(age('not-a-date')).toBe('刚刚')
    expect(groupLabel('not-a-date')).toBe('今天')
  })
})
