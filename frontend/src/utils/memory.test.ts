import { describe, expect, it } from 'vitest'
import {
  activePreferences,
  archiveReason,
  archiveTime,
  archivedItems,
  categoryLabel,
  groupActivePreferences,
  preferenceText,
  proposedPreferences,
} from './memory'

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
    expect(categoryLabel('note')).toBe('备注')
    expect(categoryLabel('custom')).toBe('其他偏好')
  })
})

describe('long-term preference presentation', () => {
  const items = [
    { id: 'diet', status: 'active', category: 'diet', value: { restriction: '海鲜' } },
    { id: 'pace', status: 'active', category: 'pace', value: { preference: '慢' } },
    { id: 'pending', status: 'proposed', category: 'home', value: { description: '杭州' } },
    { id: 'archived', status: 'archived', category: 'interest', value: { description: '摄影' } },
    { id: 'companion-noise', status: 'active', category: 'companion', value: { description: '老人' } },
    { id: 'raw-noise', status: 'active', category: 'note', value: { text: 'count: 1; rooms: 2' } },
    { id: 'trip-scope-noise', status: 'active', category: 'note', value: '房型 大床房' },
    { id: 'unknown-object', status: 'active', category: 'diet', value: { rooms: 1 } },
  ]

  it('normalizes supported values into human Chinese', () => {
    expect(preferenceText('diet', { restriction: '海鲜' })).toBe('不吃海鲜')
    expect(preferenceText('diet', { religious: '清真', restriction: '宗教饮食' })).toBe('不吃清真')
    expect(preferenceText('mobility', { limitation: '走太久' })).toBe('行动限制：走太久')
    expect(preferenceText('pace', { preference: '慢' })).toBe('慢节奏')
    expect(preferenceText('interest', ['博物馆', '摄影'])).toBe('喜欢 博物馆、摄影')
    expect(preferenceText('home', { description: '上海' })).toBe('上海')
    expect(preferenceText('note', { text: '希望先确认交通' })).toBe('希望先确认交通')
  })

  it('isolates active from proposed and archived rows', () => {
    expect(activePreferences(items).map((item) => item.id)).toEqual(['diet', 'pace'])
    expect(proposedPreferences(items).map((item) => item.id)).toEqual(['pending'])
    expect(archivedItems(items).map((item) => item.id)).toEqual(['archived'])
  })

  it('groups only canonical active Chinese categories and hides old noise', () => {
    expect(groupActivePreferences(items)).toEqual([
      { category: 'diet', rows: [items[0]] },
      { category: 'pace', rows: [items[1]] },
    ])
    expect(preferenceText('companion', { description: '老人' })).toBeNull()
    expect(preferenceText('note', { text: '同行 1 人' })).toBeNull()
    expect(preferenceText('note', 'rooms: 1; room_type: 大床房')).toBeNull()
    expect(preferenceText('note', { text: '2099年1月1日出发，同行 2 人' })).toBeNull()
    expect(preferenceText('home', { description: '预算 3000 元' })).toBeNull()
    expect(preferenceText('diet', { restriction: '海鲜', rooms: 1 })).toBeNull()
    expect(preferenceText('mobility', { limitation: 'count: 1' })).toBeNull()
    expect(preferenceText('home', { name: '上海' })).toBeNull()
  })
})
