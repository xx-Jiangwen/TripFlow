import { describe, expect, it } from 'vitest'
import { archiveReason, archiveTime, archivedItems, categoryLabel } from './memory'

describe('archived memory presentation', () => {
  it('filters archived rows and explains forgotten and merged rows', () => {
    const items = [
      { status: 'active', updated_at: '2026-12-15T10:00:00Z' },
      {
        status: 'archived',
        updated_at: '2026-12-14T10:00:00Z',
        evidence: {
          forgotten: {
            reason: 'end_date_passed',
            at: '2026-12-14 09:00:00',
          },
        },
      },
      {
        status: 'archived',
        updated_at: '2026-12-13T10:00:00Z',
        evidence: { merged_into: 'keeper-1' },
      },
    ]
    expect(archivedItems(items).map((item) => item.status)).toEqual(['archived', 'archived'])
    expect(archiveReason(items[1])).toBe('行程结束日期已过')
    expect(archiveTime(items[1])).toBe('2026-12-14 09:00:00')
    expect(archiveReason(items[2])).toBe('已合并到另一条记忆')
    expect(archiveTime(items[2])).toBe('2026-12-13T10:00:00Z')
    expect(archiveReason({ status: 'archived', evidence: {} })).toBe('手动归档')
    expect(categoryLabel('diet')).toBe('饮食')
    expect(categoryLabel('custom')).toBe('custom')
  })
})
