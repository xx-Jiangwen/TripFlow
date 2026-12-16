import { describe, expect, it } from 'vitest'
import { groupTrips, lifecycleLabel, type TripListItem } from './trips'

const trips: TripListItem[] = [
  { trip_id: 'draft-new', title: '东京草稿', origin: 'topic', updated_at: '2026-12-14T10:00:00Z' },
  { trip_id: 'saved-new', title: '大阪已保存', origin: 'saved', updated_at: '2026-12-13T10:00:00Z' },
  { trip_id: 'draft-old', title: '京都草稿', origin: 'topic', updated_at: '2026-12-12T10:00:00Z' },
  { trip_id: 'saved-old', title: '北京已保存', origin: 'saved', updated_at: '2026-12-11T10:00:00Z' },
]

describe('trip origin grouping', () => {
  it('places saved trips before a separate draft group while preserving newest-first order', () => {
    const grouped = groupTrips(trips)
    expect(grouped.saved.map((trip) => trip.trip_id)).toEqual(['saved-new', 'saved-old'])
    expect(grouped.drafts.map((trip) => trip.trip_id)).toEqual(['draft-new', 'draft-old'])
  })

  it('hides drafts when the saved-only filter is active', () => {
    const grouped = groupTrips(trips, true)
    expect(grouped.saved.map((trip) => trip.trip_id)).toEqual(['saved-new', 'saved-old'])
    expect(grouped.drafts).toEqual([])
  })

  it('maps lifecycle states to the three visible badges', () => {
    expect(lifecycleLabel('planning')).toBe('规划中')
    expect(lifecycleLabel('ongoing')).toBe('进行中')
    expect(lifecycleLabel('ended')).toBe('已结束')
    expect(lifecycleLabel(null)).toBe('规划中')
  })
})
