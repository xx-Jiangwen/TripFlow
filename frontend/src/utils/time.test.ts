import { describe, expect, it } from 'vitest'
import { formatMessageTime } from './time'

describe('message timestamps', () => {
  it('renders a local time and tolerates missing or invalid values', () => {
    expect(formatMessageTime('2026-12-10T08:30:00')).toMatch(/\d{2}:\d{2}/)
    expect(formatMessageTime('2026-12-10T08:30:00')).toBe(
      formatMessageTime('2026-12-10T08:30:00Z'),
    )
    expect(formatMessageTime()).toBe('')
    expect(formatMessageTime('not-a-date')).toBe('')
  })
})
